"""Hardened F11 CI workflow and composite-action exit-masking helpers."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import TypeGuard

_VERIFY_CMD_RE = re.compile(r"\b(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)\b")
_SET_PLUS_E_RE = re.compile(r"(?m)(?:^|[;&|]\s*)set\s+[+-]*\+e\b")
_IF_VERIFY_RE = re.compile(r"(?m)(?:^|[;&]\s*)if\s+[^#\n]*\b(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)\b")
_BANG_VERIFY_RE = re.compile(r"(?m)(?:^|[;&|]\s*)!\s+[^#\n]*\b(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)\b")
_EXIT_ARITH_ZERO_RE = re.compile(r"\bexit\s+\$\(\(\s*0\s*\)\)")
_PWSH_TRY_CATCH_RE = re.compile(r"\btry\s*\{[\s\S]*?(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)[\s\S]*?\}\s*catch\b", re.IGNORECASE)
_IF_FALSE_EXPR_RE = re.compile(r"\bfalse\s*&&|\b&&\s*false\b|^\s*false\s*$", re.IGNORECASE)
_VAR_ASSIGN_PYTEST_RE = re.compile(r"(?m)^\s*([A-Za-z_]\w*)\s*=\s*['\"]?pytest['\"]?\s*$")
_WRAPPER_PYTEST_RE = re.compile(r"\b(?:nice|timeout|env|time|nohup)\b[^\n;|&]*\bpytest\b([^\n;|&]*)")
_PY_C_PREFIX_RE = re.compile(r"\bpython3?\s+-c\s+")
_DOUBLE_ESCAPES = frozenset({'"', "\\", "$", "`"})
_HEREDOC_START_RE = re.compile(r"<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?")
_SHELL_HEREDOC_RE = re.compile(r"\b(?:bash|sh|zsh|dash|python3?)\b[^\n]*<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?")


def _short_rs_verdict(tok: str, tokens: list[str], idx: int) -> bool:
    val = tok[2:] if len(tok) > 2 else (tokens[idx + 1] if idx + 1 < len(tokens) else "")
    return "s" in val


def _pytest_rs_verdict(tok: str, tokens: list[str], idx: int) -> bool | None:
    if tok == "--reportchars" or tok.startswith("--reportchars="):
        return False
    if tok == "--report-chars":
        return idx + 1 < len(tokens) and "s" in tokens[idx + 1]
    if tok.startswith("--report-chars="):
        return "s" in tok.split("=", 1)[1]
    if tok.startswith("-r") and not tok.startswith("--"):
        return _short_rs_verdict(tok, tokens, idx)
    return None


def _check_pytest_tokens_rs(tokens: list[str]) -> bool:
    has_rs = False
    for i, tok in enumerate(tokens):
        verdict = _pytest_rs_verdict(tok, tokens, i)
        if verdict is not None:
            has_rs = verdict
    return has_rs


def _check_pytest_args_rs(raw_args: str) -> bool:
    return _check_pytest_tokens_rs(raw_args.split())


def _is_pytest_main_call(node: ast.AST) -> TypeGuard[ast.Call]:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr != "main":
        return False
    return isinstance(func.value, ast.Name) and func.value.id == "pytest"


def _extract_str_seq(arg_node: ast.AST) -> list[str] | None:
    if not isinstance(arg_node, (ast.List, ast.Tuple)):
        return None
    tokens: list[str] = []
    for elt in arg_node.elts:
        if not isinstance(elt, ast.Constant) or not isinstance(elt.value, str):
            return None
        tokens.append(elt.value)
    return tokens


def _extract_pytest_main_args(call: ast.Call) -> list[str] | None:
    if any(kw.arg is None for kw in call.keywords):
        return None
    kw_args = [kw.value for kw in call.keywords if kw.arg == "args"]
    if len(kw_args) != (0 if call.args else 1):
        return None
    return _extract_str_seq(call.args[0] if call.args else kw_args[0])


def _check_inline_pytest_code(code: str, ctx: str) -> str | None:
    if "pytest.main" not in code:
        return None
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return f"unparseable inline python pytest.main snippet in {ctx}"
    calls = [node for node in ast.walk(tree) if _is_pytest_main_call(node)]
    if not calls:
        return f"indirect inline python pytest.main reference disallowed in {ctx}"
    for call in calls:
        tokens = _extract_pytest_main_args(call)
        if tokens is None or not _check_pytest_tokens_rs(tokens):
            return f"inline python pytest.main missing -rs in {ctx}"
    return None


def _extract_shell_heredocs(script: str) -> list[str]:
    lines = script.splitlines()
    bodies: list[str] = []
    idx = 0
    while idx < len(lines):
        m = _SHELL_HEREDOC_RE.search(lines[idx])
        if m:
            delim = m.group(1)
            chunk: list[str] = []
            idx += 1
            while idx < len(lines) and lines[idx].lstrip("\t") != delim:
                chunk.append(lines[idx])
                idx += 1
            bodies.append("\n".join(chunk))
        idx += 1
    return bodies


def _check_var_indirect_pytest(script: str, ctx: str) -> str | None:
    for m in _VAR_ASSIGN_PYTEST_RE.finditer(script):
        var = m.group(1)
        if re.search(rf"\$\{{?{re.escape(var)}\}}?\b", script):
            return f"indirect variable pytest invocation (${var}) disallowed in {ctx}"
    return None


def _read_double_quoted(script: str, start: int) -> str:
    out: list[str] = []
    i = start + 1
    n = len(script)
    while i < n:
        ch = script[i]
        if ch == "\\" and i + 1 < n and script[i + 1] in _DOUBLE_ESCAPES:
            out.append(script[i + 1])
            i += 2
            continue
        if ch == '"':
            return "".join(out)
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_py_c_snippet(script: str, start: int) -> str:
    if start >= len(script):
        return ""
    ch = script[start]
    if ch == "'":
        end = script.find("'", start + 1)
        return script[start + 1 :] if end == -1 else script[start + 1 : end]
    if ch == '"':
        return _read_double_quoted(script, start)
    m = re.match(r"[^\s;|&]+", script[start:])
    return m.group(0) if m else ""


def _check_wrapped_and_inline_pytest(script: str, ctx: str) -> str | None:
    for m in _WRAPPER_PYTEST_RE.finditer(script):
        if not _check_pytest_args_rs(m.group(1)):
            return f"wrapped pytest call missing -rs in {ctx}: {m.group(0)}"
    for m in _PY_C_PREFIX_RE.finditer(script):
        err = _check_inline_pytest_code(_extract_py_c_snippet(script, m.end()), ctx)
        if err is not None:
            return err
    return None


_SCRIPT_EVASION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_SET_PLUS_E_RE, "exit-code masking ('set +e') found in {ctx}"),
    (_IF_VERIFY_RE, "exit-code masking ('if <verify>') found in {ctx}"),
    (_BANG_VERIFY_RE, "exit-code masking ('! <verify>') found in {ctx}"),
    (_EXIT_ARITH_ZERO_RE, "exit-code masking ('exit $((0))') found in {ctx}"),
)


def _check_single_script_evasions(script: str, eff_shell: object, ctx: str) -> str | None:
    for pat, tmpl in _SCRIPT_EVASION_PATTERNS:
        if pat.search(script):
            return tmpl.format(ctx=ctx)
    if isinstance(eff_shell, str) and eff_shell.lower() == "pwsh" and _PWSH_TRY_CATCH_RE.search(script):
        return f"PowerShell try/catch exit masking found in {ctx}"
    return _check_var_indirect_pytest(script, ctx) or _check_wrapped_and_inline_pytest(script, ctx)


def _has_heredoc_mask(body: str) -> bool:
    return any(tok in body for tok in ("||", "set +e", "exit 0"))


def check_f11_script_evasions(script: str, eff_shell: object, ctx: str) -> str | None:
    err = _check_single_script_evasions(script, eff_shell, ctx)
    if err:
        return err
    for body in _extract_shell_heredocs(script):
        if _VERIFY_CMD_RE.search(body) and _has_heredoc_mask(body):
            return f"exit-code masking inside shell heredoc in {ctx}"
        body_err = _check_single_script_evasions(body, eff_shell, f"{ctx}:heredoc")
        if body_err:
            return body_err
    return None


def check_f11_step_if_expr(raw_if: object, run_script: str, ctx: str) -> str | None:
    if isinstance(raw_if, str) and _VERIFY_CMD_RE.search(run_script):
        cleaned = raw_if.strip()
        if cleaned.startswith("${{") and cleaned.endswith("}}"):
            cleaned = cleaned[3:-2].strip()
        if _IF_FALSE_EXPR_RE.search(cleaned):
            return f"verification step disabled via always-false 'if' expression in {ctx}: {raw_if!r}"
    return None


def _collect_walk_actions(actions_dir: Path) -> list[Path]:
    found: set[Path] = set()
    for cur_root, dirnames, filenames in os.walk(actions_dir, followlinks=False):
        cur = Path(cur_root)
        for dname in list(dirnames):
            if (dpath := cur / dname).is_symlink():
                found.add(dpath / "action.yml")
                dirnames.remove(dname)
        found.update(cur / fname for fname in filenames if fname in ("action.yml", "action.yaml"))
    return sorted(found)


def collect_composite_actions(root: Path) -> list[Path]:
    actions_dir = root / ".github" / "actions"
    if (root / ".github").is_symlink() or actions_dir.is_symlink():
        return [actions_dir / "action.yml"]
    return _collect_walk_actions(actions_dir) if actions_dir.is_dir() else []
