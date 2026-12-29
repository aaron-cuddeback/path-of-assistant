"""F11 shell resolution, pipefail preconditions, and pytest arg extraction."""

from __future__ import annotations

import importlib.util
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

__all__ = ["_check_step_pipefail", "_defaults_run_shell", "_iter_pytest_args_from_line", "_resolve_step_shell", "_strip_cmd_prefixes"]

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)
_is_obj_dict = _FC.is_obj_dict
_as_str_dict = _FC.as_str_dict

_S = _FC.load_sib(__file__, "_fitness_f11_shell.py", "_poa_fitness_f11_shell")
_blank_quotes = _S._blank_quotes
_split_line_segments_with_sep = _S._split_line_segments_with_sep
_split_line_segments = _S._split_line_segments
_is_pure_pipefail_enable = _S._is_pure_pipefail_enable
_PIPE_VERIFY_RE = _S._PIPE_VERIFY_RE
_PIPEFAIL_STEP_META_RE = _S._PIPEFAIL_STEP_META_RE
_PIPE_VERIFY_CTRL_PREFIX_RE = _S._PIPE_VERIFY_CTRL_PREFIX_RE
_BACKGROUND_AMP_RE = _S._BACKGROUND_AMP_RE
_ENV_ASSIGN_RE = _S._ENV_ASSIGN_RE
_SIMPLE_WRAPPERS = _S._SIMPLE_WRAPPERS
_TIMEOUT_VALUE_FLAGS = _S._TIMEOUT_VALUE_FLAGS
_PY_VALUE_FLAGS = _S._PY_VALUE_FLAGS
_PYTHON_BIN_RE = _S._PYTHON_BIN_RE

def _defaults_run_shell(container: object) -> object:
    if not _is_obj_dict(container):
        return None
    defaults = _as_str_dict(container.get("defaults"))
    if defaults is None:
        return None
    run_cfg = _as_str_dict(defaults.get("run"))
    return run_cfg.get("shell") if run_cfg is not None else None


def _resolve_step_shell(
    raw_doc: dict[object, object],
    job_dict: dict[str, object],
    step_dict: dict[str, object],
) -> object:
    if step_dict.get("shell") is not None:
        return step_dict["shell"]
    for candidate in (_defaults_run_shell(job_dict), _defaults_run_shell(raw_doc)):
        if candidate is not None:
            return candidate
    return "pwsh" if "windows" in str(job_dict.get("runs-on") or "").lower() else None


def _check_pipefail_preconditions(
    unquoted_lines: list[str], eff_shell: object, env_keys: set[str], ctx: str
) -> str | None:
    if eff_shell is not None and (not isinstance(eff_shell, str) or eff_shell.lower() != "bash"):
        return f"verification command piped without pipefail in {ctx} (unsupported shell for POSIX pipefail)"
    if env_keys & {"BASH_ENV", "ENV", "SHELLOPTS"}:
        return f"verification command piped without pipefail in {ctx} (shell startup/option env override disallowed)"
    if any(_PIPEFAIL_STEP_META_RE.search(uq) for uq in unquoted_lines):
        return f"verification command piped without pipefail in {ctx} (shell metaprogramming disallowed in piped verification step)"
    return None


def _is_piped_verify_guarded(seg_stripped: str, unquoted_seg: str, pipefail_on: bool, unconditional: bool) -> bool:
    if not (pipefail_on and unconditional):
        return False
    if _PIPE_VERIFY_CTRL_PREFIX_RE.match(seg_stripped):
        return False
    return not _BACKGROUND_AMP_RE.search(unquoted_seg)


def _step_pipefail_line(line: str, state: list[bool], ctx: str) -> str | None:
    for prev_sep, seg in _split_line_segments_with_sep(line, split_pipes=False):
        unquoted_seg = _blank_quotes(seg)
        seg_stripped = unquoted_seg.strip()
        if not seg_stripped:
            continue
        unconditional = not state[1] and prev_sep in ("", ";")
        state[1] = False
        if _PIPE_VERIFY_RE.search(unquoted_seg):
            if not _is_piped_verify_guarded(seg_stripped, unquoted_seg, state[0], unconditional):
                return f"verification command piped without pipefail in {ctx} (remove the pipe or put 'set -eo pipefail' immediately before it)"
            state[0] = False
        else:
            state[0] = unconditional and _is_pure_pipefail_enable(seg)
    return None


def _check_step_pipefail(logical_lines: list[str], eff_shell: object, env_keys: set[str], ctx: str) -> str | None:
    unquoted_lines = [_blank_quotes(line) for line in logical_lines]
    if not any(_PIPE_VERIFY_RE.search(uq) for uq in unquoted_lines):
        return None
    pre_err = _check_pipefail_preconditions(unquoted_lines, eff_shell, env_keys, ctx)
    if pre_err:
        return pre_err
    state = [False, False]  # [pipefail_on, pending_cond]
    for line, uq in zip(logical_lines, unquoted_lines, strict=True):
        err = _step_pipefail_line(line, state, ctx)
        if err:
            return err
        state[1] = uq.rstrip().endswith(("&&", "||"))
    return None


def _skip_timeout_prefix(tokens: list[str], i: int) -> int:
    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        i += 2 if tokens[i] in _TIMEOUT_VALUE_FLAGS else 1
    return i + 1 if i < len(tokens) else i


def _strip_cmd_prefixes(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok) or tok in _SIMPLE_WRAPPERS:
            i += 1
            continue
        if tok.replace("\\", "/").rsplit("/", 1)[-1].lower() == "timeout":
            i = _skip_timeout_prefix(tokens, i)
            continue
        break
    return tokens[i:]


def _match_python_m_pytest(rem: list[str], j: int) -> tuple[bool, list[str] | None]:
    tok = rem[j]
    if tok == "-m":
        ok = j + 1 < len(rem) and rem[j + 1] in ("pytest", "py.test")
        return True, (rem[j + 2 :] if ok else None)
    if tok.startswith("-m"):
        return True, (rem[j + 1 :] if tok[2:] in ("pytest", "py.test") else None)
    return False, None


def _extract_python_pytest_args(rem: list[str]) -> list[str] | None:
    j = 1
    while j < len(rem):
        tok = rem[j]
        if tok in _PY_VALUE_FLAGS:
            j += 2
            continue
        matched, args = _match_python_m_pytest(rem, j)
        if matched:
            return args
        if tok.startswith("-"):
            j += 1
            continue
        return None
    return None


def _extract_seg_pytest_args(seg: str) -> list[str] | None:
    try:
        tokens = shlex.split(seg)
    except ValueError:
        tokens = seg.split()
    rem = _strip_cmd_prefixes(tokens)
    if not rem:
        return None
    cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
    if cmd_base in ("pytest", "py.test"):
        return rem[1:]
    if _PYTHON_BIN_RE.match(cmd_base) or cmd_base == "py":
        return _extract_python_pytest_args(rem)
    return None


def _iter_pytest_args_from_line(line: str) -> list[list[str]]:
    found: list[list[str]] = []
    for raw_seg in _split_line_segments(line):
        seg = raw_seg.strip()
        if not seg:
            continue
        args = _extract_seg_pytest_args(seg)
        if args is not None:
            found.append(args)
    return found
