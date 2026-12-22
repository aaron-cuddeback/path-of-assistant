"""Shell-free Google Gemini REST chat loop backed strictly by the 17 PoE 2 MCP tools."""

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
from app.tools import trade_price

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
MCP_SERVER_PATH = BACKEND_DIR / "mcp_server.py"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_API_KEY_SETTING = "gemini_api_key"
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
MAX_TOOL_RESULT_CHARS = 32_000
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
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str):
        try:
            return int(val)
        except ValueError:
            return 0
    return 0


def _read_saved_gemini_key() -> str:
    try:
        raw = json.loads(trade_price.SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    data = _as_str_dict(raw)
    val = data.get(GEMINI_API_KEY_SETTING)
    return val.strip() if isinstance(val, str) else ""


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


def is_allowed_gemini_model(model: str) -> bool:
    return model in ALLOWED_GEMINI_MODEL_IDS


def validate_gemini_model(model: str, default: str = "gemini-3.5-flash") -> str:
    candidate = (model or "").strip()
    if not candidate:
        return default
    if candidate not in ALLOWED_GEMINI_MODEL_IDS:
        raise ValueError(f"Unsupported Gemini model: {candidate}")
    return candidate


def _convert_schema(schema: object) -> dict[str, object]:
    """Convert MCP JSON Schema fragments into Gemini Schema syntax."""
    schema_dict = _as_str_dict(schema)
    if not schema_dict:
        return {"type": "STRING"}

    any_of = _as_obj_list(schema_dict.get("anyOf"))
    if any_of:
        non_null = [b for b in (_as_str_dict(item) for item in any_of) if b and b.get("type") != "null"]
        if non_null:
            merged = dict(non_null[0])
            if "description" in schema_dict and "description" not in merged:
                merged["description"] = schema_dict["description"]
            return _convert_schema(merged)
        return {"type": "STRING"}

    raw_type = schema_dict.get("type")
    if isinstance(raw_type, list):
        non_null_types = [t for t in _as_obj_list(schema_dict.get("type")) if t != "null"]
        raw_type = non_null_types[0] if non_null_types else "string"

    type_map = {
        "string": "STRING",
        "integer": "INTEGER",
        "number": "NUMBER",
        "boolean": "BOOLEAN",
        "array": "ARRAY",
        "object": "OBJECT",
    }
    g_type = type_map.get(str(raw_type or "string").lower(), "STRING")
    out: dict[str, object] = {"type": g_type}

    desc = schema_dict.get("description")
    if isinstance(desc, str) and desc:
        out["description"] = desc
    enum_vals = _as_obj_list(schema_dict.get("enum"))
    if enum_vals:
        out["enum"] = [str(v) for v in enum_vals]
    if g_type == "ARRAY":
        out["items"] = _convert_schema(schema_dict.get("items") or {"type": "string"})
    if g_type == "OBJECT":
        props_in = _as_str_dict(schema_dict.get("properties"))
        if props_in:
            converted_props: dict[str, object] = {k: _convert_schema(v) for k, v in props_in.items()}
            out["properties"] = converted_props
            req = _as_obj_list(schema_dict.get("required"))
            valid_req = [str(r) for r in req if str(r) in converted_props]
            if valid_req:
                out["required"] = valid_req
    return out


def mcp_tools_to_gemini_declarations(tools: Sequence[mcp_types.Tool]) -> list[dict[str, object]]:
    """Build Gemini functionDeclarations exclusively from discovered MCP tools."""
    declarations: list[dict[str, object]] = []
    for tool in tools:
        declarations.append(
            {
                "name": tool.name,
                "description": (tool.description or "")[:1024],
                "parameters": _convert_schema(tool.input_schema),
            }
        )
    return declarations


def _extract_image_parts(image_paths: Sequence[str] | None) -> list[dict[str, object]]:
    parts: list[dict[str, object]] = []
    mime_by_ext = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }
    for raw_path in image_paths or ():
        path = Path(raw_path)
        if not path.is_file():
            continue
        mime = mime_by_ext.get(path.suffix.lower())
        if not mime:
            continue
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(path.read_bytes()).decode("ascii")}})
    return parts


def _extract_tool_text(result: mcp_types.CallToolResult) -> str:
    chunks: list[str] = []
    for item in result.content:
        if isinstance(item, mcp_types.TextContent):
            chunks.append(item.text)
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
            err_obj = _as_str_dict(err_body.get("error"))
            detail = str(err_obj.get("message") or "")
        except ValueError:
            detail = resp.text[:300]
        raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {detail or 'request failed'}")
    return _as_str_dict(resp.json())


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

    server_script = mcp_server_path or MCP_SERVER_PATH
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(server_script)],
        cwd=str(BACKEND_DIR),
        env=scrub_env(),
    )

    usage_total: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
    streamed_any = False

    try:
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                try:
                    await session.initialize()
                    tool_listing = await session.list_tools()
                    mcp_tools = list(tool_listing.tools)
                    allowed_names = {t.name for t in mcp_tools}
                    declarations = mcp_tools_to_gemini_declarations(mcp_tools)

                    user_parts: list[dict[str, object]] = [{"text": prompt}]
                    user_parts.extend(_extract_image_parts(image_paths))
                    contents: list[dict[str, object]] = [{"role": "user", "parts": user_parts}]

                    async with httpx.AsyncClient(timeout=httpx.Timeout(float(timeout_seconds), connect=15.0)) as client:
                        for _round in range(MAX_TOOL_ROUNDS):
                            body: dict[str, object] = {
                                "contents": contents,
                                "tools": [{"functionDeclarations": declarations}] if declarations else [],
                            }
                            if system_instruction:
                                body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

                            data = await _post_gemini(client, safe_model, api_key, body)
                            _add_usage(usage_total, _extract_usage(data))

                            candidates = _as_obj_list(data.get("candidates"))
                            if not candidates:
                                yield {
                                    "type": "_turn_error",
                                    "message": "Gemini returned no candidates.",
                                    "streamed_any_delta": streamed_any,
                                }
                                return
                            first_candidate = _as_str_dict(candidates[0])
                            content_obj = _as_str_dict(first_candidate.get("content"))
                            raw_parts = _as_obj_list(content_obj.get("parts"))
                            parts_dicts = [_as_str_dict(p) for p in raw_parts if _as_str_dict(p)]
                            contents.append({"role": "model", "parts": parts_dicts})

                            func_calls = [
                                _as_str_dict(p.get("functionCall"))
                                for p in parts_dicts
                                if "functionCall" in p
                            ]
                            text_chunks = [
                                text_val
                                for text_val in (p.get("text") for p in parts_dicts)
                                if isinstance(text_val, str) and text_val
                            ]

                            if not func_calls:
                                full_text = "".join(text_chunks).strip()
                                if full_text:
                                    streamed_any = True
                                    yield {"type": "token", "text": full_text}
                                yield {
                                    "type": "_turn_result",
                                    "conversation_id": "",
                                    "response": full_text,
                                    "usage": usage_total,
                                    "streamed_any_delta": streamed_any,
                                }
                                return

                            response_parts: list[dict[str, object]] = []
                            for fc in func_calls:
                                t_name = str(fc.get("name") or "")
                                t_args = _as_str_dict(fc.get("args"))
                                if t_name not in allowed_names:
                                    response_parts.append(
                                        {
                                            "functionResponse": {
                                                "name": t_name,
                                                "response": {"error": f"Tool '{t_name}' is not in the MCP allowlist."},
                                            }
                                        }
                                    )
                                    continue
                                yield {"type": "status", "tool": t_name, "label": f"Calling {t_name}..."}
                                try:
                                    result = await session.call_tool(t_name, t_args)
                                    result_text = _extract_tool_text(result)
                                    payload_out: dict[str, object]
                                    try:
                                        parsed: object = json.loads(result_text)
                                        parsed_dict = _as_str_dict(parsed)
                                        payload_out = parsed_dict if parsed_dict else {"result": parsed}
                                    except ValueError:
                                        payload_out = {"result": result_text}
                                except _TURN_ERRORS as exc:
                                    payload_out = {"error": str(exc)[:300]}
                                response_parts.append(
                                    {"functionResponse": {"name": t_name, "response": payload_out}}
                                )
                            contents.append({"role": "user", "parts": response_parts})

                        yield {
                            "type": "_turn_error",
                            "message": f"Exceeded maximum MCP tool rounds ({MAX_TOOL_ROUNDS}).",
                            "streamed_any_delta": streamed_any,
                        }
                except _TURN_ERRORS as exc:
                    logger.warning("Gemini MCP turn failed: %s", exc)
                    yield {
                        "type": "_turn_error",
                        "message": str(exc)[:400],
                        "streamed_any_delta": streamed_any,
                    }
    except _TURN_ERRORS as exc:
        logger.warning("Gemini MCP turn failed: %s", exc)
        yield {
            "type": "_turn_error",
            "message": str(exc)[:400],
            "streamed_any_delta": streamed_any,
        }


async def oneshot_gemini_text(prompt: str, timeout_seconds: int = 60, model: str | None = None) -> str | None:
    """Single non-tool Gemini REST request (used for item translation fallback)."""
    api_key = resolve_gemini_api_key()
    if not api_key:
        return None
    settings = get_settings()
    chosen = model or settings.selected_models.get("gemini") or settings.gemini_fast_model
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
    candidates = _as_obj_list(data.get("candidates"))
    if not candidates:
        return None
    first_candidate = _as_str_dict(candidates[0])
    content_obj = _as_str_dict(first_candidate.get("content"))
    parts = _as_obj_list(content_obj.get("parts"))
    text = "".join(
        str(part_dict.get("text") or "")
        for part_dict in (_as_str_dict(p) for p in parts)
        if part_dict
    ).strip()
    return text or None
