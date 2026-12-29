"""Hardened F11 CI workflow and composite-action exit-masking helpers."""

from __future__ import annotations

import re
from pathlib import Path

_VERIFY_CMD_RE = re.compile(r"\b(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)\b")
_SET_PLUS_E_RE = re.compile(r"(?m)(?:^|[;&|]\s*)set\s+[+-]*\+e\b")
_IF_VERIFY_RE = re.compile(r"(?m)(?:^|[;&]\s*)if\s+[^#\n]*\b(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)\b")
_BANG_VERIFY_RE = re.compile(r"(?m)(?:^|[;&|]\s*)!\s+[^#\n]*\b(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)\b")
_EXIT_ARITH_ZERO_RE = re.compile(r"\bexit\s+\$\(\(\s*0\s*\)\)")
_PWSH_TRY_CATCH_RE = re.compile(r"\btry\s*\{[\s\S]*?(?:pytest|fitness_checks|check_call_contracts|check_diagnostic_ratchet|npm\s+test|check:shape)[\s\S]*?\}\s*catch\b", re.IGNORECASE)
_IF_FALSE_EXPR_RE = re.compile(r"\bfalse\s*&&|\b&&\s*false\b|^\s*false\s*$", re.IGNORECASE)
_VAR_ASSIGN_PYTEST_RE = re.compile(r"(?m)^\s*([A-Za-z_]\w*)\s*=\s*['\"]?pytest['\"]?\s*$")
_WRAPPER_PYTEST_RE = re.compile(r"\b(?:nice|timeout|env|time|nohup)\b[^\n;|&]*\bpytest\b([^\n;|&]*)")
_PY_C_PYTEST_RE = re.compile(r"\bpython3?\s+-c\s+(['\"])([\s\S]*?)\1")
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


def _check_pytest_args_rs(raw_args: str) -> bool:
    tokens = raw_args.split()
    for i, tok in enumerate(tokens):
        verdict = _pytest_rs_verdict(tok, tokens, i)
        if verdict is not None:
            return verdict
    return False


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


def _check_wrapped_and_inline_pytest(script: str, ctx: str) -> str | None:
    for m in _WRAPPER_PYTEST_RE.finditer(script):
        if not _check_pytest_args_rs(m.group(1)):
            return f"wrapped pytest call missing -rs in {ctx}: {m.group(0)}"
    for m in _PY_C_PYTEST_RE.finditer(script):
        code = m.group(2)
        if "pytest.main" in code and "-rs" not in code and "--report-chars" not in code:
            return f"inline python pytest.main missing -rs in {ctx}"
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


def collect_composite_actions(root: Path) -> list[Path]:
    actions_dir = root / ".github" / "actions"
    if not actions_dir.is_dir():
        return []
    found = [*actions_dir.rglob("action.yml"), *actions_dir.rglob("action.yaml")]
    return sorted(set(found))
