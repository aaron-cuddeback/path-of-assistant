"""Hardened F03 evasion checks (string folding, environ spreads, dynamic imports, indirection, eval/exec)."""

from __future__ import annotations

import ast
import functools
import importlib.util
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)

_EXEC_MODS = frozenset({"subprocess", "pty", "_posixsubprocess", "os", "posix", "nt"})
_EXEC_ATTRS = frozenset({
    "run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput", "system",
    "popen", "spawn", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp",
    "spawnvpe", "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
    "fork_exec", "create_subprocess_exec", "create_subprocess_shell",
})
_BANNED_CLI = (
    "--dangerously-skip-permissions", "--yolo", "--force", "--allow-all-tools",
    "--allow-all-urls", "--dangerously-allow-all", "OPENCODE_PERMISSION",
)

type _AliasSets = tuple[set[str], set[str], set[str], set[str]]


def _fold_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _fold_str(node.left), _fold_str(node.right)
        return (left + right) if (left is not None and right is not None) else None
    return None


def _is_os_environ(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and isinstance(node.value, ast.Name)
        and node.value.id in ("os", "_os")
    )


def _folded_cli_err(node: ast.AST, rel: str) -> str | None:
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)):
        return None
    folded = _fold_str(node)
    if not folded:
        return None
    for tok in _BANNED_CLI:
        if tok in folded:
            return f"banned CLI token {tok!r} (folded) in {rel}:{node.lineno}"
    return None


def _dict_environ_spread_err(node: ast.Dict, rel: str) -> str | None:
    has_spread = any(k is None and _is_os_environ(v) for k, v in zip(node.keys, node.values, strict=True))
    return f"raw os.environ spread in {rel}:{node.lineno}" if has_spread else None


def _call_environ_copy_err(node: ast.Call, rel: str) -> str | None:
    fn = node.func
    if isinstance(fn, ast.Name) and fn.id == "dict" and node.args and _is_os_environ(node.args[0]):
        return f"raw dict(os.environ) copy in {rel}:{node.lineno}"
    if isinstance(fn, ast.Attribute) and fn.attr == "copy" and _is_os_environ(fn.value):
        return f"raw os.environ.copy() in {rel}:{node.lineno}"
    return None


def _environ_spread_err(node: ast.AST, rel: str) -> str | None:
    if isinstance(node, ast.Dict):
        return _dict_environ_spread_err(node, rel)
    if isinstance(node, ast.Call):
        return _call_environ_copy_err(node, rel)
    return None


def _collect_env_and_cli_err(nodes: list[ast.AST], rel: str, *, allow_environ: bool) -> str | None:
    for node in nodes:
        err = _folded_cli_err(node, rel)
        if err:
            return err
        if not allow_environ:
            env_err = _environ_spread_err(node, rel)
            if env_err:
                return env_err
    return None


def _record_import_alias(node: ast.Import, exec_names: set[str], importlib_mods: set[str]) -> None:
    for al in node.names:
        name = al.asname or al.name.split(".", 1)[0]
        if al.name.split(".", 1)[0] in _EXEC_MODS:
            exec_names.add(name)
        if al.name == "importlib":
            importlib_mods.add(name)


def _record_import_from_alias(node: ast.ImportFrom, exec_names: set[str], imp_funcs: set[str]) -> None:
    if not node.module:
        return
    top = node.module.split(".", 1)[0]
    if top == "importlib":
        imp_funcs.update((al.asname or al.name) for al in node.names if al.name == "import_module")
    elif top in _EXEC_MODS:
        exec_names.update((al.asname or al.name) for al in node.names if al.name in _EXEC_ATTRS)


def _propagate_name_alias(tgt: str, src_name: str, aliases: _AliasSets) -> None:
    exec_names, imp_funcs, getattr_names, _ = aliases
    for bucket in (exec_names, imp_funcs, getattr_names):
        if src_name in bucket:
            bucket.add(tgt)


def _propagate_assign_alias(node: ast.Assign, aliases: _AliasSets) -> None:
    if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
        return
    tgt, val = node.targets[0].id, node.value
    if isinstance(val, ast.Name):
        _propagate_name_alias(tgt, val.id, aliases)
        return
    _, imp_funcs, _, importlib_mods = aliases
    if isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name) and val.value.id in importlib_mods and val.attr == "import_module":
        imp_funcs.add(tgt)


def _collect_aliases(nodes: list[ast.AST]) -> _AliasSets:
    exec_names: set[str] = set()
    imp_funcs: set[str] = {"__import__"}
    getattr_names: set[str] = {"getattr"}
    importlib_mods: set[str] = set()
    aliases: _AliasSets = (exec_names, imp_funcs, getattr_names, importlib_mods)
    for node in nodes:
        if isinstance(node, ast.Import):
            _record_import_alias(node, exec_names, importlib_mods)
        elif isinstance(node, ast.ImportFrom):
            _record_import_from_alias(node, exec_names, imp_funcs)
    for node in nodes:
        if isinstance(node, ast.Assign):
            _propagate_assign_alias(node, aliases)
    return aliases


def _is_getattr_import_module(fn: ast.expr, getattr_names: set[str], importlib_mods: set[str]) -> bool:
    if not (isinstance(fn, ast.Call) and isinstance(fn.func, ast.Name)):
        return False
    if fn.func.id not in getattr_names or len(fn.args) < 2:
        return False
    arg0 = fn.args[0]
    return isinstance(arg0, ast.Name) and arg0.id in importlib_mods and _fold_str(fn.args[1]) == "import_module"


def _is_dyn_import_target(node: ast.Call, aliases: _AliasSets) -> bool:
    _, imp_funcs, getattr_names, importlib_mods = aliases
    fn = node.func
    if isinstance(fn, ast.Name) and fn.id in imp_funcs:
        return True
    if isinstance(fn, ast.Attribute) and fn.attr in ("import_module", "__import__"):
        allowed = importlib_mods | {"builtins", "_builtins"}
        return isinstance(fn.value, ast.Name) and fn.value.id in allowed
    return _is_getattr_import_module(fn, getattr_names, importlib_mods)


def _is_exec_module_expr(expr: ast.expr, exec_names: set[str]) -> bool:
    return isinstance(expr, ast.Name) and expr.id in exec_names


def _check_getattr_fn_call(node: ast.Call, exec_names: set[str], getattr_names: set[str]) -> str | None:
    if not (isinstance(node.func, ast.Name) and node.func.id in getattr_names and len(node.args) >= 2):
        return None
    if not _is_exec_module_expr(node.args[0], exec_names):
        return None
    attr = _fold_str(node.args[1])
    return f"getattr_exec:{attr or '<dynamic>'}" if (attr is None or attr in _EXEC_ATTRS) else None


def _check_getattribute_call(node: ast.Call, exec_names: set[str]) -> str | None:
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "__getattribute__" and len(node.args) >= 2):
        return None
    if not _is_exec_module_expr(node.args[0], exec_names):
        return None
    return f"getattribute_exec:{_fold_str(node.args[1]) or '<dynamic>'}"


def _check_dyn_import_call(node: ast.Call, aliases: _AliasSets) -> str | None:
    if not (_is_dyn_import_target(node, aliases) and node.args):
        return None
    mod_val = _fold_str(node.args[0])
    if mod_val is None or mod_val.split(".", 1)[0] in _EXEC_MODS:
        return f"dynamic_import:{mod_val or '<dynamic>'}"
    return None


def _check_exec_arg_call(node: ast.Call, exec_names: set[str], getattr_names: set[str]) -> str | None:
    if not (isinstance(node.func, ast.Name) and node.func.id not in (getattr_names | {"isinstance"})):
        return None
    if any(_is_exec_module_expr(arg, exec_names) for arg in node.args):
        return f"exec_module_arg:{node.func.id}"
    return None


def _is_evasion_call(node: ast.Call, aliases: _AliasSets) -> str | None:
    exec_names, _, getattr_names, _ = aliases
    if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
        return f"banned_eval_exec:{node.func.id}"
    return (
        _check_dyn_import_call(node, aliases)
        or _check_getattr_fn_call(node, exec_names, getattr_names)
        or _check_getattribute_call(node, exec_names)
        or _check_exec_arg_call(node, exec_names, getattr_names)
    )


def _check_sys_modules_subscript(node: ast.Subscript, val: ast.Attribute) -> str | None:
    if not (val.attr == "modules" and isinstance(val.value, ast.Name) and val.value.id == "sys"):
        return None
    key = _fold_str(node.slice)
    return f"sys_modules_exec:{key}" if (key and key.split(".", 1)[0] in _EXEC_MODS) else None


def _check_subscript_evasion(node: ast.Subscript, exec_names: set[str]) -> str | None:
    val = node.value
    if not isinstance(val, ast.Attribute):
        return None
    if val.attr == "__dict__" and _is_exec_module_expr(val.value, exec_names):
        return "dunder_dict_exec"
    return _check_sys_modules_subscript(node, val)


def _scan_exec_evasions(nodes: list[ast.AST], rel: str, *, allow_exec: bool) -> str | None:
    if allow_exec:
        return None
    aliases = _collect_aliases(nodes)
    for node in nodes:
        if isinstance(node, ast.Call):
            hit = _is_evasion_call(node, aliases)
            if hit:
                return f"F03 evasion {hit} in {rel}:{node.lineno}"
        elif isinstance(node, ast.Subscript):
            hit = _check_subscript_evasion(node, aliases[0])
            if hit:
                return f"F03 evasion {hit} in {rel}:{node.lineno}"
    return None


_CLI_ESCAPE_RE = re.compile(r"\\(?:[xXuUN0-7]|[\r\n])")
_STR_PREFIX_RE = re.compile(r"""[rRuU]["']""")
_CLI_STRIP_RE = re.compile(r"""["'()+\s]+""")
_ENV_SPREAD_RE = re.compile(r"(?:\*\*|\bdict\s*\()[\s(#]*_?os\s*\.\s*environ\b|\b_?os\s*\.\s*environ\s*\.\s*copy\b")
_UNCOND_EXEC_RE = re.compile(r"\b(?:eval|exec)\s*\(|__import__|import_module|\.modules\b")
_NON_OS_MOD_RE = re.compile(
    r"(?m)(?:^[ \t]*|[;:][ \t]*)(?:import|from)\b(?:[^\n#\\]|\\\r?\n)*\b(?:subprocess|pty|_posixsubprocess|posix|nt|importlib)\b"
)
_OS_IMPORT_RE = re.compile(r"(?m)(?:^[ \t]*|[;:][ \t]*)(?:import|from)\b(?:[^\n#\\]|\\\r?\n)*\bos\b")
_OCTAL_ESC_RE = re.compile(r"\\[0-7]")
_OS_EVASION_RE = re.compile(
    r"\bos\s*\.\s*(?:__getattribute__|__dict__)|\bfrom\s+os\s+import\b|\bimport\b[^\n]*\bos\b[^\n]*\bas\b|[(,=\[{]\s*os\b(?!\s*\.)"
)
_UNCOND_EXEC_TOKS = ("eval(", "eval ", "eval\t", "eval\n", "exec(", "exec ", "exec\t", "exec\n", "__import__", "import_module", ".modules")
_NON_OS_MOD_TOKS = ("subprocess", "pty", "_posixsubprocess", " posix", ",posix", "\tposix", "\nposix", "importlib", " nt", ",nt", "\tnt", "\nnt")
_OS_IMPORT_TOKS = (" os", ",os", "\tos", "\nos")
_LEAF_TYPES = (ast.Constant, ast.Name, ast.Load, ast.Store, ast.Del, ast.alias)
_RELEVANT_TYPES = (ast.BinOp, ast.Dict, ast.Call, ast.Import, ast.ImportFrom, ast.Assign, ast.Subscript)
_CHILD_FIELD_CACHE: dict[type[ast.AST], tuple[str, ...]] = {}


def _has_tok(src: str, toks: tuple[str, ...]) -> bool:
    return any(t in src for t in toks)


def _walk_fast(root: ast.AST) -> list[ast.AST]:
    out: list[ast.AST] = []
    stack: list[ast.AST] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, _RELEVANT_TYPES):
            out.append(node)
        if not isinstance(node, _LEAF_TYPES):
            _FC.push_ast_children(node, stack, _CHILD_FIELD_CACHE)
    return out


def _cli_window(lines: list[str], start_ln: int, end_ln: int) -> str:
    lo, hi = max(0, start_ln - 1), min(len(lines) - 1, end_ln + 1)
    while lo > 0 and any(c in lines[lo - 1] for c in "\"'+"):
        lo -= 1
    while hi + 1 < len(lines) and any(c in lines[hi + 1] for c in "\"'+"):
        hi += 1
    return "\n".join(lines[lo : hi + 1])


def _has_quote_before(src: str, idx: int) -> bool:
    i = idx - 1
    while i >= 0 and src[i] in " \t\r\n)\\":
        i -= 1
    return i >= 0 and src[i] in "\"'"


def _has_quote_after(src: str, idx: int) -> bool:
    j, n = idx + 1, len(src)
    while j < n and src[j] in " \t\r\n(\\":
        j += 1
    if j < n and src[j] == "#":
        return True
    if j < n and src[j] in "rRuU":
        j += 1
    return j < n and src[j] in "\"'"


_CLI_ESC_TOKS = ("\\x", "\\u", "\\U", "\\N")


def _chunk_needs_cli_ast(chunk: str) -> bool:
    if "-" not in chunk and "OPENCODE" not in chunk and not _has_tok(chunk, _CLI_ESC_TOKS) and _OCTAL_ESC_RE.search(chunk) is None:
        return False
    if _CLI_ESCAPE_RE.search(chunk) is not None or "#" in chunk or _STR_PREFIX_RE.search(chunk) is not None:
        return True
    collapsed = _CLI_STRIP_RE.sub("", chunk)
    return any(tok in collapsed for tok in _BANNED_CLI)


def _needs_cli_ast(src: str) -> bool:
    pos, lines = src.find("+"), None
    while pos != -1:
        if _has_quote_before(src, pos) and _has_quote_after(src, pos):
            lines = lines if lines is not None else src.splitlines()
            ln = src.count("\n", 0, pos)
            if _chunk_needs_cli_ast(_cli_window(lines, ln, ln)):
                return True
        pos = src.find("+", pos + 1)
    return False


def _has_exec_import(src: str) -> bool:
    if "import" not in src and "from" not in src:
        return False
    if _has_tok(src, _NON_OS_MOD_TOKS) and _NON_OS_MOD_RE.search(src) is not None:
        return True
    return _has_tok(src, _OS_IMPORT_TOKS) and _OS_IMPORT_RE.search(src) is not None and _OS_EVASION_RE.search(src) is not None


def _needs_exec_ast(src: str) -> bool:
    return (_has_tok(src, _UNCOND_EXEC_TOKS) and _UNCOND_EXEC_RE.search(src) is not None) or _has_exec_import(src)


def _may_spread_env(src: str) -> bool:
    return "environ" in src and any(t in src for t in ("**", "dict", ".copy")) and _ENV_SPREAD_RE.search(src) is not None


def _f03_flags(src: str, *, allow_environ: bool, allow_exec: bool) -> tuple[bool, bool, bool]:
    return _needs_cli_ast(src), (not allow_environ) and _may_spread_env(src), (not allow_exec) and _needs_exec_ast(src)


def _parse_f03_source(src: str, rel: str, tree: ast.Module | None, parse_fn: Callable[[str, str], ast.Module] | None) -> ast.Module:
    return tree if tree is not None else (parse_fn(src, rel) if parse_fn is not None else ast.parse(src, filename=rel))


def check_f03_evasions_in_file(src: str, rel: str, *, allow_environ: bool, allow_exec: bool, tree: ast.Module | None = None, parse_fn: Callable[[str, str], ast.Module] | None = None) -> str | None:
    need_cli, need_env, need_exec = _f03_flags(src, allow_environ=allow_environ, allow_exec=allow_exec)
    if not any((need_cli, need_env, need_exec)):
        return None
    nodes = _walk_fast(_parse_f03_source(src, rel, tree, parse_fn))
    if need_cli or need_env:
        if (err := _collect_env_and_cli_err(nodes, rel, allow_environ=not need_env)) is not None:
            return err
    return _scan_exec_evasions(nodes, rel, allow_exec=not need_exec)


def _iter_f03_extra(root: Path, snap: object) -> list[tuple[str, str]]:
    raw_files: object = getattr(snap, "raw_files", None)
    text_fn: object = getattr(snap, "text", None)
    if _FC.is_obj_dict(raw_files) and callable(text_fn):
        return [(rel, txt if isinstance(txt := text_fn(rel), str) else "") for rel in sorted(k for k in raw_files if isinstance(k, str) and k.startswith("backend/scripts/") and k.endswith(".py"))]
    scripts_dir = root / "backend" / "scripts"
    if not scripts_dir.is_dir():
        return []
    return list(map(functools.partial(_FC.read_rel_text, root), sorted(scripts_dir.rglob("*.py"))))


def check_f03_extra_trees(root: Path, allowed_exec: frozenset[str], *, parse_fn: Callable[[str, str], ast.Module] | None = None, snap: object = None) -> str | None:
    if not (root / "backend" / "scripts").is_dir():
        return None
    for rel, src in _iter_f03_extra(root, snap):
        allowed = rel in allowed_exec
        if (err := check_f03_evasions_in_file(src, rel, allow_environ=allowed, allow_exec=allowed, parse_fn=parse_fn)) is not None:
            return err
    return None
