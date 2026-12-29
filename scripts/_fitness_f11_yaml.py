"""F11 verify metadata, shell -c nesting, exit masking, and pytest -rs checks."""

from __future__ import annotations

import importlib.util
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

__all__ = ["_check_nested_shell_c", "_check_shell_lines", "_check_verify_step_metadata"]

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)

_S = _FC.load_sib(__file__, "_fitness_f11_shell.py", "_poa_fitness_f11_shell")
_P = _FC.load_sib(__file__, "_fitness_f11_pipefail.py", "_poa_fitness_f11_pipefail")
_advance_quote_state = _S._advance_quote_state
_blank_quotes = _S._blank_quotes
_strip_shell_comments_and_join = _S._strip_shell_comments_and_join
_is_continue_on_error_enabled = _S._is_continue_on_error_enabled
_is_always_false_if = _S._is_always_false_if
_has_pytest_rs_flag = _S._has_pytest_rs_flag
_split_line_segments = _S._split_line_segments
_BACKGROUND_AMP_RE = _S._BACKGROUND_AMP_RE
_SHELL_C_NAMES = _S._SHELL_C_NAMES
_CTRL_PREFIX_RE = _S._CTRL_PREFIX_RE
_LINE_EXIT_ZERO_RE = _S._LINE_EXIT_ZERO_RE
_BARE_EXIT_RE = _S._BARE_EXIT_RE
_ALWAYS_TRUE_CMD_RE = _S._ALWAYS_TRUE_CMD_RE
_VERIFY_KW_RE = _S._VERIFY_KW_RE
_strip_cmd_prefixes = _P._strip_cmd_prefixes
_iter_pytest_args_from_line = _P._iter_pytest_args_from_line
_check_step_pipefail = _P._check_step_pipefail

def _check_verify_shell(eff_shell: object, ctx: str) -> str | None:
    if eff_shell is None:
        return None
    if not isinstance(eff_shell, str) or eff_shell.lower() not in ("bash", "pwsh"):
        return f"unsupported shell {eff_shell!r} on verification step in {ctx} (use default, 'bash', or 'pwsh')"
    return None


def _check_verify_step_metadata(
    step_dict: dict[str, object],
    job_flags: tuple[bool, bool],
    eff_shell: object,
    ctx: str,
) -> str | None:
    job_coe, job_if_false = job_flags
    if job_coe or _is_continue_on_error_enabled(step_dict.get("continue-on-error")):
        return f"continue-on-error: true on verification {'job' if job_coe else 'step'} in {ctx}"
    if job_if_false or _is_always_false_if(step_dict.get("if")):
        return f"always-false 'if' condition on verification {'job' if job_if_false else 'step'} in {ctx}"
    return _check_verify_shell(eff_shell, ctx)


def _is_short_c_flag(tok: str) -> bool:
    return not tok.startswith("--") and "c" in tok[1:]


def _parse_shell_c_args(rem: list[str]) -> tuple[bool, str] | None:
    has_pf = False
    i = 1
    while i + 1 < len(rem):
        tok = rem[i]
        if tok == "--" or not tok.startswith("-"):
            return None
        if tok.endswith("o"):
            has_pf = has_pf or rem[i + 1] == "pipefail"
            i += 2
            continue
        if _is_short_c_flag(tok):
            return has_pf, rem[i + 1]
        i += 1
    return None


def _extract_shell_c_invocation(seg: str) -> tuple[str, bool, str] | None:
    if "sh" not in seg.lower() or "-" not in seg:
        return None
    try:
        tokens = shlex.split(seg)
    except ValueError:
        return None
    rem = _strip_cmd_prefixes(tokens)
    if not rem:
        return None
    cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if cmd_base not in _SHELL_C_NAMES:
        return None
    parsed = _parse_shell_c_args(rem)
    return (cmd_base, parsed[0], parsed[1]) if parsed is not None else None


def _split_unquoted_brace_clauses(seg: str) -> list[str]:
    if "{" not in seg:
        return [seg]
    pieces: list[str] = []
    start = 0
    state = [False, False, False]
    for i, ch in enumerate(seg):
        if _advance_quote_state(ch, state) or any(state[:2]):
            continue
        if ch == "{" and (i == 0 or seg[i - 1] != "$"):
            pieces.append(seg[start:i])
            start = i + 1
    pieces.append(seg[start:])
    return pieces


def _strip_clause_prefix(clause: str) -> str:
    s = clause.strip()
    while s:
        if s.startswith("("):
            s = s[1:].lstrip()
            continue
        m = _CTRL_PREFIX_RE.match(s)
        if m:
            s = s[m.end() :].lstrip()
            continue
        break
    return s


def _is_zero_or_true_clause(clause: str, *, allow_bare_exit: bool) -> str | None:
    stripped = _strip_clause_prefix(clause)
    if not stripped:
        return None
    if _LINE_EXIT_ZERO_RE.match(stripped):
        return "'exit 0'"
    if not allow_bare_exit and _BARE_EXIT_RE.match(stripped):
        return "'exit'"
    if _ALWAYS_TRUE_CMD_RE.match(stripped):
        return "'true'/':'"
    return None


def _check_clause_exit_masking(clause: str, line: str, state: list[bool], ctx: str) -> str | None:
    if _VERIFY_KW_RE.search(_blank_quotes(clause)):
        state[0] = True
        return None
    inv = _extract_shell_c_invocation(clause)
    if inv is not None and _VERIFY_KW_RE.search(inv[2]):
        state[0] = True
        if _BACKGROUND_AMP_RE.search(_blank_quotes(clause)):
            return f"exit-code masking ('&') found in {ctx}: {line} (remove background execution so failures stop the job)"
        return None
    if not state[0]:
        return None
    mask = _is_zero_or_true_clause(clause, allow_bare_exit=state[1])
    if mask:
        return f"exit-code masking ({mask}) found in {ctx}: {line} (remove the fallback so failures stop the job)"
    return None


def _check_pipe_seg_masking(pipe_seg: str, line: str, state: list[bool], ctx: str) -> str | None:
    uq_pipe_seg = _blank_quotes(pipe_seg)
    v_match = _VERIFY_KW_RE.search(uq_pipe_seg)
    if v_match is not None and _BACKGROUND_AMP_RE.search(uq_pipe_seg[v_match.end() :]):
        return f"exit-code masking ('&') found in {ctx}: {line} (remove background execution so failures stop the job)"
    for seg in _split_line_segments(pipe_seg, split_pipes=True):
        for clause in _split_unquoted_brace_clauses(seg):
            err = _check_clause_exit_masking(clause, line, state, ctx)
            if err:
                return err
    return None


def _check_step_exit_masking(logical_lines: list[str], eff_shell: object, ctx: str) -> str | None:
    allow_bare_exit = not (isinstance(eff_shell, str) and eff_shell.lower() == "pwsh")
    state = [False, allow_bare_exit]
    for line in logical_lines:
        if "||" in _blank_quotes(line):
            return f"exit-code masking ('||') found in {ctx}: {line} (remove the fallback so failures stop the job)"
        for pipe_seg in _split_line_segments(line, split_pipes=False):
            err = _check_pipe_seg_masking(pipe_seg, line, state, ctx)
            if err:
                return err
    return None


def _check_step_pytest_rs(logical_lines: list[str], ctx: str) -> str | None:
    for line in logical_lines:
        for pytest_args in _iter_pytest_args_from_line(line):
            if not _has_pytest_rs_flag(pytest_args):
                return (
                    f"pytest call missing -rs skip summary in {ctx}: pytest {' '.join(pytest_args)} "
                    "(add '-rs' or include 's' in '--report-chars=...')"
                )
    return None


def _check_seg_shell_c(seg: str, env_keys: set[str], ctx: str, depth: int) -> str | None:
    for clause in _split_unquoted_brace_clauses(seg):
        inv = _extract_shell_c_invocation(clause)
        if inv is None:
            continue
        if depth >= 4:
            return f"nested shell -c depth limit exceeded in {ctx}"
        sub_shell, has_pf, inner_script = inv
        inner_lines = _strip_shell_comments_and_join(inner_script)
        if has_pf and sub_shell == "bash":
            inner_lines = ["set -eo pipefail", *inner_lines]
        err = _check_shell_lines(inner_lines, sub_shell, env_keys, ctx, depth=depth + 1)
        if err:
            return err
    return None


def _check_nested_shell_c(logical_lines: list[str], env_keys: set[str], ctx: str, depth: int) -> str | None:
    for line in logical_lines:
        for seg in _split_line_segments(line, split_pipes=True):
            err = _check_seg_shell_c(seg, env_keys, ctx, depth)
            if err:
                return err
    return None


def _check_shell_lines(
    logical_lines: list[str],
    eff_shell: object,
    env_keys: set[str],
    ctx: str,
    *,
    depth: int = 0,
) -> str | None:
    return (
        _check_step_pipefail(logical_lines, eff_shell, env_keys, ctx)
        or _check_step_exit_masking(logical_lines, eff_shell, ctx)
        or _check_step_pytest_rs(logical_lines, ctx)
        or _check_nested_shell_c(logical_lines, env_keys, ctx, depth)
    )
