"""F03 exec-alias tracking and fast AST traversal helpers."""

from __future__ import annotations

import ast
import re
from typing import TypeGuard

__all__ = [
    "ASYNCIO_SUBPROCESS_FUNCS", "OS_EXEC_FUNCS", "PTY_EXEC_FUNCS", "SUBPROCESS_FUNCS",
    "_DYNAMIC_IMPORT_PREFIXES", "_ExecAliases", "_collect_ast_exec_inputs",
    "_exec_ref_kind", "_getattr_target", "_has_backslash_continuation",
    "_record_exec_import", "_record_exec_import_from",
    "_should_scan_exec_ast", "_walk_ast_fast",
]

SUBPROCESS_FUNCS = frozenset({"Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"})
ASYNCIO_SUBPROCESS_FUNCS = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
OS_EXEC_FUNCS = frozenset({
    "system", "popen", "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp",
    "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp",
    "spawnvpe", "posix_spawn", "posix_spawnp", "fork", "forkpty", "startfile",
})
PTY_EXEC_FUNCS = frozenset({"spawn"})


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


_DYNAMIC_IMPORT_PREFIXES = ("subprocess", "pty", "asyncio", "os", "posix", "nt")
_SUBPROC_PREFILTER_RE = re.compile(r"\b(?:subprocess|pty|create_subprocess_exec|create_subprocess_shell)\b")
_OS_MOD_HINT_RE = re.compile(r"\b(?:os|posix|nt)\b")
_OS_EXEC_PREFILTER_RE = re.compile(r"\b(?:" + "|".join(sorted(OS_EXEC_FUNCS)) + r")\b")
_ESCAPED_CALL_RE = re.compile(r"\\(?:x|u|U)")
_DYN_DISPATCH_RE = re.compile(r"\b(?:getattr|__getattribute__|__import__|import_module)\b")
_EXEC_IMPORT_HINT_RE = re.compile(r"\b(?:subprocess|pty|asyncio|os|posix|nt|importlib|__import__)\b")


class _ExecAliases:
    def __init__(self) -> None:
        self.sub_mods: set[str] = set()
        self.sub_funcs: set[str] = set()
        self.os_mods: set[str] = set()
        self.os_funcs: set[str] = set()
        self.asyncio_mods: set[str] = set()
        self.asyncio_sub_mods: set[str] = set()
        self.asyncio_funcs: set[str] = set()
        self.pty_mods: set[str] = set()
        self.pty_funcs: set[str] = set()
        self.importlib_mods: set[str] = set()
        self.import_module_funcs: set[str] = set()

    def has_exec(self) -> bool:
        return any((
            self.sub_mods, self.sub_funcs, self.os_mods, self.os_funcs,
            self.asyncio_mods, self.asyncio_sub_mods, self.asyncio_funcs, self.pty_mods, self.pty_funcs,
        ))

    def has_dyn_import(self, text: str) -> bool:
        return bool(self.importlib_mods or self.import_module_funcs or "__import__" in text)

    def prune_unused_os(self, text: str) -> None:
        if self.os_mods and not _os_aliases_may_exec(self.os_mods, text):
            self.os_mods.clear()

    def prune_unused_asyncio(self, text: str) -> None:
        if self.asyncio_mods and not _asyncio_aliases_may_exec(self.asyncio_mods, text):
            self.asyncio_mods.clear()


_AST_LEAF_TYPES = (
    ast.Constant, ast.Name, ast.Load, ast.Store, ast.Del, ast.alias,
    ast.cmpop, ast.operator, ast.unaryop, ast.boolop,
)
_NON_AST_LIST_FIELDS: dict[type[ast.AST], frozenset[str]] = {
    ast.Global: frozenset({"names"}),
    ast.Nonlocal: frozenset({"names"}),
    ast.MatchClass: frozenset({"kwd_attrs"}),
    ast.Module: frozenset({"type_ignores"}),
}
_CHILD_FIELDS_CACHE: dict[type[ast.AST], tuple[str, ...]] = {}


def _node_child_fields(node_cls: type[ast.AST]) -> tuple[str, ...]:
    cached = _CHILD_FIELDS_CACHE.get(node_cls)
    if cached is None:
        skip = _NON_AST_LIST_FIELDS.get(node_cls, frozenset())
        cached = tuple(f for f in node_cls._fields if f != "ctx" and f not in skip)
        _CHILD_FIELDS_CACHE[node_cls] = cached
    return cached


def _push_ast_list(stack: list[ast.AST], items: list[object]) -> None:
    for item in items:
        if isinstance(item, ast.AST):
            stack.append(item)


def _push_ast_children(stack: list[ast.AST], node: ast.AST) -> None:
    if isinstance(node, _AST_LEAF_TYPES):
        return
    for field in _node_child_fields(type(node)):
        val: object = getattr(node, field, None)
        if isinstance(val, ast.AST):
            stack.append(val)
        elif val and _is_obj_list(val):
            _push_ast_list(stack, val)


def _walk_ast_fast(root: ast.AST, keep: tuple[type[ast.AST], ...] | None = None) -> list[ast.AST]:
    nodes: list[ast.AST] = []
    stack: list[ast.AST] = [root]
    while stack:
        cur = stack.pop()
        if keep is None or isinstance(cur, keep):
            nodes.append(cur)
        _push_ast_children(stack, cur)
    return nodes


_WS_CONT = r"(?:\s|\\\r?\n|#[^\n]*\n)*"


def _asyncio_aliases_may_exec(asyncio_mods: set[str], text: str) -> bool:
    mods = "|".join(re.escape(m) for m in sorted(asyncio_mods))
    pat = (
        rf"\b(?:{mods})\b{_WS_CONT}(?:\.{_WS_CONT}(?:create_subprocess_exec|create_subprocess_shell|subprocess|__getattribute__)\b"
        rf"|[,\)\]\}}])|={_WS_CONT}(?:{mods})\b(?!{_WS_CONT}\.)"
    )
    return re.search(pat, text) is not None


_OS_EXEC_ALT = "|".join(sorted(OS_EXEC_FUNCS))


def _os_aliases_may_exec(os_mods: set[str], text: str) -> bool:
    mods = "|".join(re.escape(m) for m in sorted(os_mods))
    pat = rf"\b(?:{mods})\b{_WS_CONT}(?:\.{_WS_CONT}(?:__getattribute__|{_OS_EXEC_ALT})\b|[,\)\]\}}])|={_WS_CONT}(?:{mods})\b(?!{_WS_CONT}\.)"
    return re.search(pat, text) is not None


_OS_FROM_OR_AS_RE = re.compile(
    rf"\bfrom\s+(?:os|posix|nt)\s+import\b|\bimport\s+(?:[^\n#\\]|\\\r?\n)*\b(?:os|posix|nt){_WS_CONT}\bas\b"
)


def _has_backslash_continuation(text: str) -> bool:
    return "\\\n" in text or "\\\r\n" in text


def _may_use_os_exec(text: str) -> bool:
    if _OS_EXEC_PREFILTER_RE.search(text) is None:
        return False
    if _has_backslash_continuation(text) or _OS_FROM_OR_AS_RE.search(text) is not None or _DYN_DISPATCH_RE.search(text) is not None:
        return True
    return _os_aliases_may_exec({"os", "posix", "nt"}, text)


_SUBPROC_TOKS = ("subprocess", "pty", "create_subprocess")
_OS_HINT_TOKS = (" os", ",os", "\tos", "\nos", " posix", ",posix", "\tposix", "\nposix", " nt", ",nt", "\tnt", "\nnt")
_ASYNC_FROM_OR_AS_RE = re.compile(r"\b(?:from\s+asyncio\b|import\s+[^\n#]*\basyncio\b[^\n#]*\bas\b)")


def _has_any_tok(text: str, toks: tuple[str, ...]) -> bool:
    return any(t in text for t in toks)


def _getattr_exec_hint(text: str) -> bool:
    if "asyncio" in text and (_asyncio_aliases_may_exec({"asyncio"}, text) or _ASYNC_FROM_OR_AS_RE.search(text) is not None):
        return True
    if _ESCAPED_CALL_RE.search(text) is not None and _has_any_tok(text, _OS_HINT_TOKS):
        return _os_aliases_may_exec({"os", "posix", "nt"}, text) or _OS_FROM_OR_AS_RE.search(text) is not None
    return False


def _dyn_exec_hint(text: str) -> bool:
    if "import_module" in text or "__import__" in text:
        return True
    return ("getattr" in text or "__getattribute__" in text) and _getattr_exec_hint(text)


def _should_scan_exec_ast(text: str) -> bool:
    if _has_any_tok(text, _SUBPROC_TOKS) and _SUBPROC_PREFILTER_RE.search(text) is not None and _EXEC_IMPORT_HINT_RE.search(text) is not None:
        return True
    if _has_any_tok(text, _OS_HINT_TOKS) and _OS_MOD_HINT_RE.search(text) is not None and _may_use_os_exec(text):
        return True
    return _dyn_exec_hint(text)


def _mod_target_set(aliases: _ExecAliases, mod_name: str) -> set[str] | None:
    if mod_name == "subprocess":
        return aliases.sub_mods
    if mod_name in ("os", "posix", "nt"):
        return aliases.os_mods
    if mod_name == "asyncio":
        return aliases.asyncio_mods
    if mod_name == "pty":
        return aliases.pty_mods
    if mod_name == "importlib":
        return aliases.importlib_mods
    return None


def _record_exec_import(node: ast.Import, aliases: _ExecAliases) -> None:
    for alias in node.names:
        if alias.name == "asyncio.subprocess" and alias.asname:
            aliases.asyncio_sub_mods.add(alias.asname)
            continue
        mod_key = alias.name if alias.asname is not None else alias.name.split(".", 1)[0]
        target_set = _mod_target_set(aliases, mod_key)
        if target_set is not None:
            target_set.add(alias.asname or mod_key)


def _record_star_import(mod: str, aliases: _ExecAliases) -> None:
    if mod == "importlib":
        aliases.import_module_funcs.add("import_module")
        return
    table = (
        (("subprocess",), aliases.sub_funcs, SUBPROCESS_FUNCS),
        (("os", "posix", "nt"), aliases.os_funcs, OS_EXEC_FUNCS),
        (("asyncio", "asyncio.subprocess"), aliases.asyncio_funcs, ASYNCIO_SUBPROCESS_FUNCS),
        (("pty",), aliases.pty_funcs, PTY_EXEC_FUNCS),
    )
    for mods, dest, funcs in table:
        if mod in mods:
            dest.update(funcs)
            return


def _from_import_target_set(mod: str, orig: str, aliases: _ExecAliases) -> set[str] | None:
    if mod == "asyncio" and orig == "subprocess":
        return aliases.asyncio_sub_mods
    table = (
        (("subprocess",), SUBPROCESS_FUNCS, aliases.sub_funcs),
        (("os", "posix", "nt"), OS_EXEC_FUNCS, aliases.os_funcs),
        (("asyncio", "asyncio.subprocess"), ASYNCIO_SUBPROCESS_FUNCS, aliases.asyncio_funcs),
        (("pty",), PTY_EXEC_FUNCS, aliases.pty_funcs),
        (("importlib",), frozenset({"import_module"}), aliases.import_module_funcs),
    )
    for mods, allowed, dest in table:
        if mod in mods and orig in allowed:
            return dest
    return None


def _record_exec_import_from(node: ast.ImportFrom, aliases: _ExecAliases) -> None:
    mod = node.module or ""
    for alias in node.names:
        if alias.name == "*":
            _record_star_import(mod, aliases)
            continue
        dest = _from_import_target_set(mod, alias.name, aliases)
        if dest is not None:
            dest.add(alias.asname or alias.name)


_EXEC_INPUT_NODES = (ast.Import, ast.ImportFrom, ast.Call, ast.Assign, ast.AnnAssign, ast.Return)


def _collect_ast_exec_inputs(tree: ast.Module) -> tuple[_ExecAliases, list[ast.Call], list[ast.expr]]:
    aliases = _ExecAliases()
    calls: list[ast.Call] = []
    value_roots: list[ast.expr] = []
    for node in _walk_ast_fast(tree, _EXEC_INPUT_NODES):
        if isinstance(node, ast.Import):
            _record_exec_import(node, aliases)
            continue
        if isinstance(node, ast.ImportFrom):
            _record_exec_import_from(node, aliases)
            continue
        if isinstance(node, ast.Call):
            calls.append(node)
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.Return)) and node.value is not None:
            value_roots.append(node.value)
    return aliases, calls, value_roots


def _is_asyncio_sub_expr(expr: ast.expr, aliases: _ExecAliases) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in aliases.asyncio_sub_mods
    return (
        isinstance(expr, ast.Attribute)
        and isinstance(expr.value, ast.Name)
        and expr.value.id in aliases.asyncio_mods
        and expr.attr == "subprocess"
    )


_ALL_EXEC_ATTRS = SUBPROCESS_FUNCS | OS_EXEC_FUNCS | ASYNCIO_SUBPROCESS_FUNCS | PTY_EXEC_FUNCS




def _exec_attr_ref_kind(expr: ast.Attribute, aliases: _ExecAliases) -> str | None:
    attr = expr.attr
    if attr not in _ALL_EXEC_ATTRS:
        return None
    if isinstance(expr.value, ast.Name):
        vid = expr.value.id
        for mod_set, func_set, prefix in (
            (aliases.sub_mods, SUBPROCESS_FUNCS, "subprocess"),
            (aliases.os_mods, OS_EXEC_FUNCS, "os"),
            (aliases.asyncio_mods, ASYNCIO_SUBPROCESS_FUNCS, "asyncio"),
            (aliases.asyncio_sub_mods, ASYNCIO_SUBPROCESS_FUNCS, "asyncio.subprocess"),
            (aliases.pty_mods, PTY_EXEC_FUNCS, "pty"),
        ):
            if vid in mod_set and attr in func_set:
                return f"{prefix}.{attr}"
    elif _is_asyncio_sub_expr(expr.value, aliases) and attr in ASYNCIO_SUBPROCESS_FUNCS:
        return f"asyncio.subprocess.{attr}"
    return None


def _exec_ref_kind(expr: ast.expr, aliases: _ExecAliases) -> str | None:
    if isinstance(expr, ast.Attribute):
        return _exec_attr_ref_kind(expr, aliases)
    if isinstance(expr, ast.Name):
        eid = expr.id
        for func_set, prefix in (
            (aliases.sub_funcs, "from_subprocess"),
            (aliases.os_funcs, "from_os"),
            (aliases.asyncio_funcs, "from_asyncio"),
            (aliases.pty_funcs, "from_pty"),
        ):
            if eid in func_set:
                return f"{prefix}:{eid}"
    return None


def _getattr_target(expr: ast.expr, aliases: _ExecAliases) -> tuple[str, frozenset[str], bool] | None:
    if isinstance(expr, ast.Name):
        table = (
            (aliases.sub_mods, "subprocess", SUBPROCESS_FUNCS, True),
            (aliases.os_mods, "os", OS_EXEC_FUNCS, False),
            (aliases.asyncio_mods, "asyncio", ASYNCIO_SUBPROCESS_FUNCS, True),
            (aliases.asyncio_sub_mods, "asyncio.subprocess", ASYNCIO_SUBPROCESS_FUNCS, True),
            (aliases.pty_mods, "pty", PTY_EXEC_FUNCS, True),
        )
        for mod_set, label, func_set, allow_dyn in table:
            if expr.id in mod_set:
                return (label, func_set, allow_dyn)
    elif _is_asyncio_sub_expr(expr, aliases):
        return ("asyncio.subprocess", ASYNCIO_SUBPROCESS_FUNCS, True)
    return None
