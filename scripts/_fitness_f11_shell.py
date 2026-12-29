"""F11 shell tokenization, comment/heredoc stripping, and pytest -rs parsers."""

from __future__ import annotations

import re
from collections import deque
from typing import TypeGuard

__all__ = [
    "_ALWAYS_TRUE_CMD_RE", "_BACKGROUND_AMP_RE", "_BARE_EXIT_RE", "_CTRL_PREFIX_RE",
    "_ENV_ASSIGN_RE", "_LINE_EXIT_ZERO_RE", "_PIPEFAIL_STEP_META_RE", "_PIPE_VERIFY_CTRL_PREFIX_RE",
    "_PIPE_VERIFY_RE", "_PYTHON_BIN_RE", "_PY_VALUE_FLAGS", "_SHA256_HEX_RE", "_SHELL_C_NAMES",
    "_SIMPLE_WRAPPERS", "_TIMEOUT_VALUE_FLAGS", "_VERIFY_KW_RE", "_WORKFLOW_KEY_RE",
    "_advance_quote_state", "_as_str_dict", "_blank_quotes", "_env_key_set", "_has_pytest_rs_flag",
    "_is_always_false_if", "_is_continue_on_error_enabled", "_is_obj_dict", "_is_obj_list",
    "_is_pure_pipefail_enable", "_split_line_segments", "_split_line_segments_with_sep",
    "_strip_shell_comments_and_join",
]

_EXIT_WRAPPER_PREFIX = r"(?:(?:command|builtin|env)(?:\s+(?:-p|--))*\s+)*"
_EXIT_ZERO_TAIL = (
    r"(?:exit\s+[\"']?0+[\"']?(?=$|[\s;&|)#}])"
    r"|\[environment\]::exit\(\s*[\"']?0+[\"']?\s*\))"
)
_BARE_EXIT_RE = re.compile(rf"^{_EXIT_WRAPPER_PREFIX}exit(?=$|[\s;&|)#}}])", re.IGNORECASE)
_LINE_EXIT_ZERO_RE = re.compile(rf"^{_EXIT_WRAPPER_PREFIX}{_EXIT_ZERO_TAIL}", re.IGNORECASE)
_ALWAYS_TRUE_CMD_RE = re.compile(
    r"^(?:(?:command|builtin|env)(?:\s+(?:-p|--))*\s+)*(?:(?:/usr)?/bin/)?(?:true(?=$|[\s;&|)#}])|:(?=$|[\s;&|)#}]))"
)
_CTRL_PREFIX_RE = re.compile(r"^(?:then|else|do)\b\s*", re.IGNORECASE)
_HEREDOC_OP_RE = re.compile(r"(?<!<)<<(-?)(?!<)")
_HEREDOC_DELIM_RE = re.compile(r"^(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z0-9_.-]+))")
_SHELL_C_NAMES = frozenset({"sh", "bash", "dash", "zsh", "ksh"})
_BACKGROUND_AMP_RE = re.compile(r"(?<![&><|])&(?![&>])")
_VERIFY_KW_RE = re.compile(
    r"\b(?:pytest|py\.test|npm\s+(?:test|run\s+(?:build|test|test:mutate))|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b"
)
_PIPE_VERIFY_RE = re.compile(
    r"\b(?:pytest|py\.test|npm\s+(?:test|run\s+(?:build|test|test:mutate))|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b[^|\n]*\|(?!\|)"
)
_PURE_PIPEFAIL_BAD_CHARS = frozenset("|{}()`$;&'\"\\<>")
_PURE_OPT_FLAG_RE = re.compile(r"^-[A-Za-z]+$")
_PURE_OPT_NAME_RE = re.compile(r"^[a-z]+$")
_PIPEFAIL_STEP_META_RE = re.compile(
    r"\b(?:trap|alias|shopt|function|eval|source|BASH_ENV|SHELLOPTS)\b|\(\s*\)|(?:^|[;&|]\s*)\.(?:\s|$)"
)
_PIPE_VERIFY_CTRL_PREFIX_RE = re.compile(r"^(?:(?:if|elif|while|until)\b|!|[{(])")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_PYTHON_BIN_RE = re.compile(r"^(?:.*/)?python(?:3(?:\.\d+)?)?(?:\.exe)?$")
_PYTEST_VALUE_FLAGS = frozenset({
    "-k", "-m", "-c", "-o", "-p", "-n", "-W", "-b",
    "--maxfail", "--tb", "--rootdir", "--confcutdir", "--ignore", "--ignore-glob",
    "--deselect", "--junitxml", "--override-ini", "--log-level", "--color",
    "--durations", "--basetemp", "--import-mode", "--capture", "--report-chars",
})
_PYTEST_SHORT_VALUE_CHARS = frozenset("kmcopnWb")
_PY_VALUE_FLAGS = frozenset({"-X", "-W"})
_SIMPLE_WRAPPERS = frozenset({"if", "then", "do", "else", "elif", "!", "time", "command", "env"})
_TIMEOUT_VALUE_FLAGS = frozenset({"-k", "--kill-after", "-s", "--signal"})
_WORKFLOW_KEY_RE = re.compile(r"^\.github/workflows/[^/\\]+\.(?:yml|yaml)$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_EXPR_WRAP_RE = re.compile(r"^\$\{\{\s*(.*?)\s*\}\}$")


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val):
        return None
    out: dict[str, object] = {}
    for k, v in val.items():
        if not isinstance(k, str):
            return None
        out[k] = v
    return out


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _toggle_quote_char(ch: str, state: list[bool]) -> bool:
    if ch == "'" and not state[1]:
        state[0] = not state[0]
        return True
    if ch == '"' and not state[0]:
        state[1] = not state[1]
        return True
    return False


def _advance_quote_state(ch: str, state: list[bool]) -> bool:
    if state[2]:
        state[2] = False
        return True
    if ch == "\\" and not state[0]:
        state[2] = True
        return True
    return _toggle_quote_char(ch, state)


def _blank_char(ch: str, state: list[bool]) -> str:
    if state[2]:
        state[2] = False
        return " " if any(state[:2]) else ch
    if ch == "\\" and not state[0]:
        state[2] = True
        return " " if state[1] else ch
    if _toggle_quote_char(ch, state):
        return ch
    return " " if any(state[:2]) else ch


_QUOTED_SEG_RE = re.compile(r"'(?:[^']*)'|\"(?:\\.|[^\"\\])*\"")


def _blank_match(m: re.Match[str]) -> str:
    return (s := m.group(0))[0] + " " * (len(s) - 2) + s[-1]
def _blank_quotes(line: str) -> str:
    if "'" not in line and '"' not in line:
        return line
    return _QUOTED_SEG_RE.sub(_blank_match, line) if "\\" not in line else "".join(_blank_char(ch, st) for st in [[False, False, False]] for ch in line)


def _is_comment_start(raw: str, idx: int, state: list[bool]) -> bool:
    if raw[idx] != "#" or state[0] or state[1]:
        return False
    return idx == 0 or raw[idx - 1] in " \t;()|&"


def _strip_shell_comment(raw: str) -> str:
    if "#" not in raw:
        return raw.rstrip()
    state = [False, False, False]
    for i, ch in enumerate(raw):
        if _advance_quote_state(ch, state):
            continue
        if _is_comment_start(raw, i, state):
            return raw[:i].rstrip()
    return raw.rstrip()


def _has_trailing_continuation(s: str) -> bool:
    if not s.endswith("\\"):
        return False
    return (len(s) - len(s.rstrip("\\"))) % 2 == 1


def _join_continuations(stripped_lines: list[str]) -> list[str]:
    joined: list[str] = []
    buf = ""
    for line in stripped_lines:
        s = line.strip()
        if not s and not buf:
            continue
        if _has_trailing_continuation(s):
            buf += s[:-1] + " "
            continue
        joined.append((buf + s).strip() if buf else s)
        buf = ""
    if buf:
        joined.append(buf.strip())
    return joined


def _extract_heredoc_delims(cleaned: str) -> list[tuple[str, bool]]:
    if "<<" not in cleaned:
        return []
    uq = _blank_quotes(cleaned)
    delims: list[tuple[str, bool]] = []
    for m in _HEREDOC_OP_RE.finditer(uq):
        rest = cleaned[m.end() :].lstrip()
        dm = _HEREDOC_DELIM_RE.match(rest)
        if not dm:
            continue
        delim = dm.group(1) if dm.group(1) is not None else (dm.group(2) if dm.group(2) is not None else dm.group(3))
        if delim:
            delims.append((delim, bool(m.group(1))))
    return delims


def _is_heredoc_end(raw: str, delim: str, strip_tabs: bool) -> bool:
    return (raw.lstrip("\t") if strip_tabs else raw) == delim


def _strip_heredocs_and_comments(script: str) -> list[str]:
    if "<<" not in script:
        return [_strip_shell_comment(raw) for raw in script.splitlines()]
    kept: list[str] = []
    pending: deque[tuple[str, bool]] = deque()
    for raw in script.splitlines():
        if pending:
            delim, strip_tabs = pending[0]
            if _is_heredoc_end(raw, delim, strip_tabs):
                pending.popleft()
            continue
        cleaned = _strip_shell_comment(raw)
        pending.extend(_extract_heredoc_delims(cleaned))
        kept.append(cleaned)
    return kept


def _strip_shell_comments_and_join(script: str) -> list[str]:
    return _join_continuations(_strip_heredocs_and_comments(script))


def _unwrap_expr(raw: str) -> str:
    text = raw.strip()
    m = _EXPR_WRAP_RE.match(text)
    return m.group(1).strip().lower() if m else text.lower()


def _is_continue_on_error_enabled(raw: object) -> bool:
    if raw is None or isinstance(raw, bool):
        return bool(raw)
    if isinstance(raw, int):
        return raw != 0
    if isinstance(raw, str):
        return _unwrap_expr(raw) not in ("", "false", "0")
    return True


def _is_always_false_if(raw: object) -> bool:
    if raw is False:
        return True
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw == 0
    if isinstance(raw, str):
        return _unwrap_expr(raw) in ("false", "0")
    return False


def _short_r_has_s(tail: str, args: list[str], i: int) -> tuple[bool, int]:
    if tail:
        return ("s" in tail), i + 1
    if i + 1 < len(args) and "s" in args[i + 1]:
        return True, i + 2
    return False, i + 2


def _short_flag_has_s(chars: str, args: list[str], i: int) -> tuple[bool | None, int]:
    for idx, ch in enumerate(chars):
        if ch == "r":
            return _short_r_has_s(chars[idx + 1 :], args, i)
        if ch in _PYTEST_SHORT_VALUE_CHARS:
            return None, i + 2 if idx + 1 == len(chars) else i + 1
    return None, i + 1


def _check_reportchars_tok(tok: str, args: list[str], i: int) -> tuple[bool | None, int]:
    if tok == "--report-chars":
        return (i + 1 < len(args) and "s" in args[i + 1]), i + 2
    return ("s" in tok.split("=", 1)[1]), i + 1


def _is_short_flag_tok(tok: str) -> bool:
    return tok.startswith("-") and not tok.startswith("--") and len(tok) >= 2


def _skip_pytest_value_flag(tok: str, i: int) -> int | None:
    if tok in _PYTEST_VALUE_FLAGS:
        return i + 2
    if len(tok) > 2 and tok[:2] in _PYTEST_VALUE_FLAGS:
        return i + 1
    return None


def _pytest_tok_step(tok: str, args: list[str], i: int) -> tuple[bool | None, bool, int]:
    if tok == "--":
        return None, True, i
    if tok == "--reportchars" or tok.startswith("--reportchars="):
        return False, True, i
    if tok == "--report-chars" or tok.startswith("--report-chars="):
        verdict, next_i = _check_reportchars_tok(tok, args, i)
        return verdict, False, next_i
    if (skip_i := _skip_pytest_value_flag(tok, i)) is not None:
        return None, False, skip_i
    if _is_short_flag_tok(tok):
        verdict, next_i = _short_flag_has_s(tok[1:], args, i)
        return verdict, False, next_i
    return None, False, i + 1


def _has_pytest_rs_flag(args: list[str]) -> bool:
    has_rs = False
    i = 0
    while i < len(args):
        verdict, stop, i = _pytest_tok_step(args[i], args, i)
        if stop:
            return has_rs if verdict is None else verdict
        if verdict is not None:
            has_rs = verdict
    return has_rs


def _match_unquoted_sep(line: str, i: int, *, split_pipes: bool) -> str | None:
    if line[i : i + 2] in ("&&", "||"):
        return line[i : i + 2]
    ch = line[i]
    if ch == ";" or (split_pipes and ch == "|"):
        return ch
    return None


def _split_line_segments_with_sep(line: str, *, split_pipes: bool = True) -> list[tuple[str, str]]:
    if ";" not in line and "|" not in line and "&" not in line:
        return [("", line)]
    segs: list[tuple[str, str]] = []
    buf: list[str] = []
    prev_sep = ""
    state = [False, False, False]
    i = 0
    while i < len(line):
        ch = line[i]
        if not _advance_quote_state(ch, state) and not any(state[:2]):
            sep = _match_unquoted_sep(line, i, split_pipes=split_pipes)
            if sep is not None:
                segs.append((prev_sep, "".join(buf)))
                prev_sep, buf = sep, []
                i += len(sep)
                continue
        buf.append(ch)
        i += 1
    segs.append((prev_sep, "".join(buf)))
    return segs


def _split_line_segments(line: str, *, split_pipes: bool = True) -> list[str]:
    return [seg for _sep, seg in _split_line_segments_with_sep(line, split_pipes=split_pipes)]


def _consume_set_flag_token(tokens: list[str], k: int) -> tuple[bool, bool, int]:
    tok = tokens[k]
    if _PURE_OPT_FLAG_RE.fullmatch(tok) is None:
        return False, False, k
    if not tok.endswith("o"):
        return True, False, k + 1
    if k + 1 >= len(tokens):
        return False, False, k
    opt = tokens[k + 1]
    if _PURE_OPT_NAME_RE.fullmatch(opt) is None:
        return False, False, k
    return True, opt == "pipefail", k + 2


def _pure_set_tokens(seg: str) -> list[str] | None:
    stripped = seg.strip()
    if not stripped or any(ch in _PURE_PIPEFAIL_BAD_CHARS for ch in stripped):
        return None
    tokens = stripped.split()
    return tokens if len(tokens) >= 3 and tokens[0] == "set" else None


def _is_pure_pipefail_enable(seg: str) -> bool:
    tokens = _pure_set_tokens(seg)
    if tokens is None:
        return False
    has_pipefail = False
    k = 1
    while k < len(tokens):
        ok, saw_pf, k = _consume_set_flag_token(tokens, k)
        if not ok:
            return False
        has_pipefail = has_pipefail or saw_pf
    return has_pipefail


def _env_key_set(raw: object) -> set[str]:
    env_dict = _as_str_dict(raw)
    return set(env_dict.keys()) if env_dict is not None else set()
