"""Shell-free Google Gemini REST chat loop backed strictly by the 18 PoE 2 MCP tools."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp import types as mcp_types
from mcp.client.stdio import stdio_client
from pydantic import TypeAdapter, ValidationError

from app.config import get_settings
from app.security.env_scrub import scrub_env
from app.security.secret_store import load_gemini_api_key
from app.tools import trade_price

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
MCP_SERVER_PATH = BACKEND_DIR / "mcp_server.py"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
_DICT_ADAPTER: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])
_LIST_ADAPTER: TypeAdapter[list[object]] = TypeAdapter(list[object])

ALLOWED_GEMINI_MODELS: tuple[dict[str, str], ...] = (
    {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite"},
    {"id": "gemini-3.5-flash", "label": "Gemini 3.5 Flash"},
    {"id": "gemini-3.1-flash-lite", "label": "Gemini 3.1 Flash-Lite"},
    {"id": "gemini-3.1-pro-preview", "label": "Gemini 3.1 Pro Preview"},
    {"id": "gemini-3-flash-preview", "label": "Gemini 3 Flash Preview"},
    {"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash"},
)
ALLOWED_GEMINI_MODEL_IDS: frozenset[str] = frozenset(m["id"] for m in ALLOWED_GEMINI_MODELS)

MAX_TOOL_ROUNDS = 8
MAX_TOOL_CALLS_PER_ROUND = 12
MAX_TOOL_RESULT_CHARS = 32_000
MAX_IMAGE_BYTES = 10 * 1024 * 1024
_TURN_ERRORS = (httpx.HTTPError, RuntimeError, OSError, ValueError, KeyError, LookupError, asyncio.TimeoutError)


def _as_str_dict(val: object) -> dict[str, object]:
    if not isinstance(val, dict):
        return {}
    try:
        return _DICT_ADAPTER.validate_python(val)
    except ValidationError:
        return {}


def _as_obj_list(val: object) -> list[object]:
    if not isinstance(val, list):
        return []
    try:
        return _LIST_ADAPTER.validate_python(val)
    except ValidationError:
        return []


def _as_int(val: object) -> int:
    if isinstance(val, (bool, int, float)):
        return int(val)
    if isinstance(val, str):
        try:
            return int(val)
        except ValueError:
            return 0
    return 0


def _read_saved_gemini_key() -> str:
    return load_gemini_api_key(trade_price.SETTINGS_FILE)


def gemini_key_source() -> str:
    """Return where the active Gemini key comes from without exposing its value."""
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return "environment"
    if _read_saved_gemini_key():
        return "settings"
    if (get_settings().gemini_api_key or "").strip():
        return "env_file"
    return "none"


def resolve_gemini_api_key() -> str:
    """Resolve Gemini API key from env, saved settings, or pydantic config without logging it."""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    saved_key = _read_saved_gemini_key()
    if saved_key:
        return saved_key
    cfg_key = (get_settings().gemini_api_key or "").strip()
    if cfg_key:
        return cfg_key
    return ""


def validate_gemini_model(model: str, default: str = "gemini-3.5-flash") -> str:
    candidate = (model or "").strip()
    if not candidate:
        return default
    if candidate not in ALLOWED_GEMINI_MODEL_IDS:
        raise ValueError(f"Unsupported Gemini model: {candidate}")
    return candidate


_GEMINI_TYPE_MAP: dict[str, str] = {
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
}
_IMAGE_MIME_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _resolve_any_of_branch(schema_dict: dict[str, object]) -> dict[str, object] | None:
    any_of = _as_obj_list(schema_dict.get("anyOf"))
    if not any_of:
        return None
    non_null = [b for item in any_of if (b := _as_str_dict(item)) and b.get("type") != "null"]
    if not non_null:
        return {}
    merged = dict(non_null[0])
    if "description" in schema_dict:
        merged.setdefault("description", schema_dict["description"])
    return merged


def _resolve_gemini_type(schema_dict: dict[str, object]) -> str:
    raw_type = schema_dict.get("type")
    type_list = _as_obj_list(raw_type)
    if isinstance(raw_type, list):
        raw_type = next((t for t in type_list if t != "null"), "string")
    return _GEMINI_TYPE_MAP.get(str(raw_type or "string").lower(), "STRING")


def _populate_object_schema(schema_dict: dict[str, object], out: dict[str, object]) -> None:
    props_in = _as_str_dict(schema_dict.get("properties"))
    if not props_in:
        return
    converted_props: dict[str, object] = {k: _convert_schema(v) for k, v in props_in.items()}
    out["properties"] = converted_props
    req = _as_obj_list(schema_dict.get("required"))
    valid_req = [str(r) for r in req if str(r) in converted_props]
    if valid_req:
        out["required"] = valid_req


def _apply_common_schema_metadata(schema_dict: dict[str, object], out: dict[str, object]) -> None:
    desc = schema_dict.get("description")
    if isinstance(desc, str) and desc:
        out["description"] = desc
    enum_vals = _as_obj_list(schema_dict.get("enum"))
    if enum_vals:
        out["enum"] = [str(v) for v in enum_vals]


def _convert_schema(schema: object) -> dict[str, object]:
    """Convert MCP JSON Schema fragments into Gemini Schema syntax."""
    schema_dict = _as_str_dict(schema)
    if not schema_dict:
        return {"type": "STRING"}

    any_of_branch = _resolve_any_of_branch(schema_dict)
    if any_of_branch is not None:
        return _convert_schema(any_of_branch) if any_of_branch else {"type": "STRING"}

    g_type = _resolve_gemini_type(schema_dict)
    out: dict[str, object] = {"type": g_type}
    _apply_common_schema_metadata(schema_dict, out)
    if g_type == "ARRAY":
        out["items"] = _convert_schema(schema_dict.get("items") or {"type": "string"})
    elif g_type == "OBJECT":
        _populate_object_schema(schema_dict, out)
    return out


def mcp_tools_to_gemini_declarations(tools: Sequence[mcp_types.Tool]) -> list[dict[str, object]]:
    """Build Gemini functionDeclarations exclusively from discovered MCP tools."""
    return [
        {
            "name": tool.name,
            "description": (tool.description or "")[:1024],
            "parameters": _convert_schema(tool.input_schema),
        }
        for tool in tools
    ]


def _is_readable_image(path: Path) -> bool:
    return not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_IMAGE_BYTES


def _encode_one_image_part(raw_path: str) -> dict[str, object] | None:
    path = Path(raw_path)
    mime = _IMAGE_MIME_BY_EXT.get(path.suffix.lower())
    if not mime or not _is_readable_image(path):
        return None
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"inline_data": {"mime_type": mime, "data": encoded}}


def _extract_image_parts(image_paths: Sequence[str] | None) -> list[dict[str, object]]:
    if not image_paths:
        return []
    return [part for part in map(_encode_one_image_part, image_paths) if part is not None]


def _extract_tool_text(result: mcp_types.CallToolResult) -> str:
    chunks = [item.text for item in result.content if isinstance(item, mcp_types.TextContent)]
    if not chunks:
        chunks.append(json.dumps(result.model_dump(mode="json"), ensure_ascii=False))
    joined = "\n".join(chunks).strip()
    if len(joined) > MAX_TOOL_RESULT_CHARS:
        return joined[:MAX_TOOL_RESULT_CHARS] + "\n...[truncated]"
    return joined or "{}"


def _extract_usage(data: dict[str, object]) -> dict[str, int]:
    meta = _as_str_dict(data.get("usageMetadata"))
    return {
        "input_tokens": _as_int(meta.get("promptTokenCount")),
        "output_tokens": _as_int(meta.get("candidatesTokenCount")),
        "cache_read_tokens": _as_int(meta.get("cachedContentTokenCount")),
    }


def _add_usage(total: dict[str, int], delta: dict[str, int]) -> None:
    for key in ("input_tokens", "output_tokens", "cache_read_tokens"):
        total[key] = total.get(key, 0) + delta.get(key, 0)


async def _post_gemini(
    client: httpx.AsyncClient,
    model: str,
    api_key: str,
    payload: dict[str, object],
) -> dict[str, object]:
    url = f"{GEMINI_API_BASE}/{model}:generateContent"
    resp = await client.post(url, headers={"x-goog-api-key": api_key}, json=payload)
    if resp.status_code >= 400:
        detail = ""
        try:
            err_body = _as_str_dict(resp.json())
            detail = str(_as_str_dict(err_body.get("error")).get("message") or "")
        except ValueError:
            detail = resp.text[:300]
        if api_key:
            detail = detail.replace(api_key, "[REDACTED]")
        raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {detail or 'request failed'}")
    return _as_str_dict(resp.json())


def _build_turn_request_body(
    contents: list[dict[str, object]],
    declarations: list[dict[str, object]],
    system_instruction: str | None,
) -> dict[str, object]:
    body: dict[str, object] = {
        "contents": contents,
        "tools": [{"functionDeclarations": declarations}] if declarations else [],
    }
    if system_instruction:
        body["systemInstruction"] = {"parts": [{"text": system_instruction}]}
    return body


def _parse_first_candidate_parts(data: dict[str, object]) -> list[dict[str, object]] | None:
    candidates = _as_obj_list(data.get("candidates"))
    if not candidates:
        return None
    first_candidate = _as_str_dict(candidates[0])
    content_obj = _as_str_dict(first_candidate.get("content"))
    raw_parts = _as_obj_list(content_obj.get("parts"))
    return [part_dict for p in raw_parts if (part_dict := _as_str_dict(p))]


def _joined_text_from_parts(parts_dicts: Sequence[dict[str, object]]) -> str:
    return "".join(
        text_val
        for text_val in (p.get("text") for p in parts_dicts)
        if isinstance(text_val, str) and text_val
    ).strip()


def _parse_tool_output_json(result_text: str) -> dict[str, object]:
    try:
        parsed: object = json.loads(result_text)
    except ValueError:
        return {"result": result_text}
    parsed_dict = _as_str_dict(parsed)
    return parsed_dict if parsed_dict else {"result": parsed}


async def _call_allowed_mcp_tool(
    session: ClientSession,
    tool_name: str,
    tool_args: dict[str, object],
    timeout_seconds: float = 60.0,
) -> dict[str, object]:
    try:
        result = await asyncio.wait_for(session.call_tool(tool_name, tool_args), timeout=timeout_seconds)
        return _parse_tool_output_json(_extract_tool_text(result))
    except _TURN_ERRORS as exc:
        return {"error": str(exc)[:300]}


async def _execute_tool_calls(
    session: ClientSession,
    func_calls: Sequence[dict[str, object]],
    allowed_names: set[str],
    timeout_seconds: float = 60.0,
) -> AsyncGenerator[tuple[dict[str, object] | None, dict[str, object] | None], None]:
    for fc in func_calls:
        t_name = str(fc.get("name") or "")
        t_args = _as_str_dict(fc.get("args"))
        if t_name not in allowed_names:
            err_resp = {"error": f"Tool '{t_name}' is not in the MCP allowlist."}
            yield None, {"functionResponse": {"name": t_name, "response": err_resp}}
            continue
        yield {"type": "status", "tool": t_name, "label": f"Calling {t_name}..."}, None
        payload_out = await _call_allowed_mcp_tool(session, t_name, t_args, timeout_seconds=timeout_seconds)
        yield None, {"functionResponse": {"name": t_name, "response": payload_out}}


async def _initialize_mcp_tools(session: ClientSession, timeout_seconds: float = 30.0) -> tuple[set[str], list[dict[str, object]]]:
    await asyncio.wait_for(session.initialize(), timeout=timeout_seconds)
    mcp_tools = list((await asyncio.wait_for(session.list_tools(), timeout=timeout_seconds)).tools)
    return {t.name for t in mcp_tools}, mcp_tools_to_gemini_declarations(mcp_tools)


def _cap_function_calls(parts_dicts: Sequence[dict[str, object]]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    kept: list[dict[str, object]] = []
    calls: list[dict[str, object]] = []
    for p in parts_dicts:
        if "functionCall" not in p:
            kept.append(p)
        elif len(calls) < MAX_TOOL_CALLS_PER_ROUND:
            kept.append(p)
            calls.append(_as_str_dict(p.get("functionCall")))
    return kept, calls


def _final_text_events(
    parts_dicts: Sequence[dict[str, object]],
    usage_total: dict[str, int],
    streamed_any: bool,
) -> list[dict[str, object]]:
    full_text = _joined_text_from_parts(parts_dicts)
    events: list[dict[str, object]] = []
    if full_text:
        streamed_any = True
        events.append({"type": "token", "text": full_text})
    events.append({"type": "_turn_result", "conversation_id": "", "response": full_text, "usage": usage_total, "streamed_any_delta": streamed_any})
    return events


async def _stream_tool_round_statuses(
    session: ClientSession,
    func_calls: Sequence[dict[str, object]],
    allowed_names: set[str],
    response_parts: list[dict[str, object]],
    timeout_seconds: float = 60.0,
) -> AsyncGenerator[dict[str, object], None]:
    async for status_ev, resp_part in _execute_tool_calls(session, func_calls, allowed_names, timeout_seconds):
        if status_ev is not None:
            yield status_ev
        if resp_part is not None:
            response_parts.append(resp_part)


async def _run_mcp_rounds(
    session: ClientSession,
    client: httpx.AsyncClient,
    model_and_key: tuple[str, str],
    contents: list[dict[str, object]],
    *,
    system_instruction: str | None = None,
    timeout_seconds: float = 60.0,
) -> AsyncGenerator[dict[str, object], None]:
    safe_model, api_key = model_and_key
    allowed_names, declarations = await _initialize_mcp_tools(session, timeout_seconds=timeout_seconds)
    usage_total: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
    streamed_any = False

    for _round in range(MAX_TOOL_ROUNDS):
        body = _build_turn_request_body(contents, declarations, system_instruction)
        data = await _post_gemini(client, safe_model, api_key, body)
        _add_usage(usage_total, _extract_usage(data))

        parts_dicts = _parse_first_candidate_parts(data)
        if parts_dicts is None:
            yield {"type": "_turn_error", "message": "Gemini returned no candidates.", "streamed_any_delta": streamed_any}
            return
        kept_parts, func_calls = _cap_function_calls(parts_dicts)
        contents.append({"role": "model", "parts": kept_parts})

        if not func_calls:
            for ev in _final_text_events(parts_dicts, usage_total, streamed_any):
                yield ev
            return

        response_parts: list[dict[str, object]] = []
        async for status_ev in _stream_tool_round_statuses(session, func_calls, allowed_names, response_parts, timeout_seconds):
            yield status_ev
        contents.append({"role": "user", "parts": response_parts})

    yield {"type": "_turn_error", "message": f"Exceeded maximum MCP tool rounds ({MAX_TOOL_ROUNDS}).", "streamed_any_delta": streamed_any}


async def _run_mcp_session(
    params: StdioServerParameters,
    timeout_seconds: int,
    model_and_key: tuple[str, str],
    contents: list[dict[str, object]],
    *,
    system_instruction: str | None = None,
) -> AsyncGenerator[dict[str, object], None]:
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
        httpx.AsyncClient(timeout=httpx.Timeout(float(timeout_seconds), connect=15.0)) as client,
    ):
        async for ev in _run_mcp_rounds(
            session, client, model_and_key, contents,
            system_instruction=system_instruction, timeout_seconds=float(timeout_seconds),
        ):
            yield ev


async def stream_gemini_mcp_turn(
    model: str,
    prompt: str,
    timeout_seconds: int = 120,
    image_paths: Sequence[str] | None = None,
    *,
    system_instruction: str | None = None,
    mcp_server_path: Path | None = None,
) -> AsyncGenerator[dict[str, object], None]:
    """Run one shell-free Gemini turn connected only to backend/mcp_server.py over scrubbed stdio."""
    api_key = resolve_gemini_api_key()
    if not api_key:
        yield {
            "type": "_turn_error",
            "message": "GEMINI_API_KEY is not configured. Add a Google Gemini API key in Settings or backend/.env.",
            "streamed_any_delta": False,
        }
        return

    try:
        safe_model = validate_gemini_model(model)
    except ValueError as exc:
        yield {"type": "_turn_error", "message": str(exc), "streamed_any_delta": False}
        return

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(mcp_server_path or MCP_SERVER_PATH)],
        cwd=str(BACKEND_DIR),
        env=scrub_env(),
    )
    user_parts: list[dict[str, object]] = [{"text": prompt}, *_extract_image_parts(image_paths)]
    contents: list[dict[str, object]] = [{"role": "user", "parts": user_parts}]
    streamed_any = False

    try:
        async for ev in _run_mcp_session(
            params,
            timeout_seconds,
            (safe_model, api_key),
            contents,
            system_instruction=system_instruction,
        ):
            if ev.get("type") == "token":
                streamed_any = True
            yield ev
    except _TURN_ERRORS as exc:
        logger.warning("Gemini MCP turn failed: %s", exc)
        yield {"type": "_turn_error", "message": str(exc)[:400], "streamed_any_delta": streamed_any}


def _select_oneshot_model(explicit_model: str | None) -> str:
    if explicit_model:
        return explicit_model
    settings = get_settings()
    return settings.selected_models.get("gemini") or settings.gemini_fast_model


async def oneshot_gemini_text(prompt: str, timeout_seconds: int = 60, model: str | None = None) -> str | None:
    """Single non-tool Gemini REST request (used for item translation fallback)."""
    api_key = resolve_gemini_api_key()
    if not api_key:
        return None
    chosen = _select_oneshot_model(model)
    try:
        safe_model = validate_gemini_model(chosen, default="gemini-3.5-flash-lite")
        async with httpx.AsyncClient(timeout=httpx.Timeout(float(timeout_seconds), connect=15.0)) as client:
            data = await _post_gemini(
                client,
                safe_model,
                api_key,
                {"contents": [{"role": "user", "parts": [{"text": prompt}]}]},
            )
    except _TURN_ERRORS as exc:
        logger.warning("Gemini one-shot failed: %s", exc)
        return None
    parts_dicts = _parse_first_candidate_parts(data)
    if not parts_dicts:
        return None
    return _joined_text_from_parts(parts_dicts) or None
