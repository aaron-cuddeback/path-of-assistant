"""Deterministic reference inventory generator and drift checker for path-of-assistant."""

from __future__ import annotations

import argparse
import ast
import difflib
import functools
import hashlib
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
DEFAULT_OUT = ROOT / "dist" / "REFERENCE.md"

NATIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ctypes", re.compile(r"\bctypes\.(?:CDLL|WinDLL|windll|Structure|create_unicode_buffer)\b")),
    ("win32_api", re.compile(r"\b(?:user32|kernel32|CreateJobObjectW|AssignProcessToJobObject|IsProcessInJob)\b")),
    ("linux_sandbox", re.compile(r"\b(?:unshare|prctl|umount2|libc\.mount|setrlimit)\b")),
    ("luajit", re.compile(r"\b(?:libluajit|lua51\.dll|luaL_newstate|luaL_loadbuffer)\b")),
)
URL_RE = re.compile(r"https?://[^\s'\"`<>)\]},;]+")
SKIP_DIRS = frozenset({".git", "node_modules", ".next", "out", ".venv", "__pycache__", "dist", ".pytest_cache"})
DOMAIN_RE = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
_DOMAIN_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".lua")
_ACTIVE_API_HOSTS = frozenset({"generativelanguage.googleapis.com", "www.poe2wiki.net", "poe2wiki.net"})
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "0.0.0.0"})


def _is_top_level_data_json(rel: str) -> bool:
    return rel.startswith("backend/data/") and rel.endswith(".json") and "/" not in rel[13:]


def _add_untracked_data_files(root: Path, git_bin: str, base_files: set[str]) -> None:
    extra = subprocess.run(
        [git_bin, "-C", str(root), "ls-files", "--others", "--exclude-standard", "--", "backend/data/*.json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if extra.returncode != 0:
        return
    for line in extra.stdout.splitlines():
        rel = line.strip()
        if _is_top_level_data_json(rel):
            base_files.add(rel)


def _git_tracked_files(root: Path) -> list[str] | None:
    git_bin = shutil.which("git")
    if not git_bin or not (root / ".git").exists():
        return None
    proc = subprocess.run([git_bin, "-C", str(root), "ls-files"], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    base_files = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    _add_untracked_data_files(root, git_bin, base_files)
    return sorted(base_files)


def _is_skipped_untracked(rel: str) -> bool:
    if not rel or _is_top_level_data_json(rel):
        return True
    return any(part in SKIP_DIRS for part in rel.split("/"))


def _list_untracked_source_files(root: Path) -> list[str]:
    git_bin = shutil.which("git")
    if not git_bin or not (root / ".git").exists():
        return []
    proc = subprocess.run(
        [git_bin, "-C", str(root), "ls-files", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return sorted(rel for line in proc.stdout.splitlines() if not _is_skipped_untracked(rel := line.strip()))


def _walk_repo_files(root: Path) -> list[str]:
    files: list[str] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if not any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            files.append(p.relative_to(root).as_posix())
    return sorted(files)


def _tracked_files(root: Path) -> list[str]:
    git_files = _git_tracked_files(root)
    return git_files if git_files is not None else _walk_repo_files(root)


def _json_record_count(data: object) -> str:
    if isinstance(data, dict):
        if "nodes" in data and isinstance(data["nodes"], (dict, list)):
            return f"{len(data)} keys ({len(data['nodes'])} nodes)"
        return f"{len(data)} keys"
    if isinstance(data, list):
        return f"{len(data)} items"
    return type(data).__name__


def _read_existing_bytes(root: Path, rel: str) -> tuple[str, bytes] | None:
    p = root / rel
    return (rel, p.read_bytes()) if p.is_file() else None


def _load_bytes_map(root: Path, rels: Iterable[str]) -> dict[str, bytes]:
    loaded = list(map(functools.partial(_read_existing_bytes, root), rels))
    return {item[0]: item[1] for item in loaded if item is not None}


def _build_data_table_row(rel: str, raw_orig: bytes) -> tuple[str, int, str, str]:
    raw = raw_orig.replace(b"\r\n", b"\n")
    sha = hashlib.sha256(raw).hexdigest()[:16]
    try:
        count_desc = _json_record_count(json.loads(raw.decode("utf-8")))
    except ValueError:
        count_desc = "invalid-json"
    return rel, len(raw), count_desc, sha


def _collect_data_tables(root: Path, tracked: list[str], raw_map: Mapping[str, bytes] | None = None) -> list[tuple[str, int, str, str]]:
    targets = sorted(r for r in tracked if _is_top_level_data_json(r))
    source_bytes = _load_bytes_map(root, targets) if raw_map is None else raw_map
    rows: list[tuple[str, int, str, str]] = []
    for rel in targets:
        raw_orig = source_bytes.get(rel)
        if raw_orig is not None:
            rows.append(_build_data_table_row(rel, raw_orig))
    return rows


def _is_backend_source(rel: str) -> bool:
    return rel.startswith("backend/") and rel.endswith(".py") and "/tests/" not in f"/{rel}"


def _native_hits_for_bytes(raw: bytes) -> list[str]:
    text = raw.decode("utf-8", errors="ignore")
    return [label for label, rx in NATIVE_PATTERNS if rx.search(text)]


def _collect_native_hooks(root: Path, tracked: list[str], raw_map: Mapping[str, bytes] | None = None) -> list[tuple[str, list[str]]]:
    targets = [r for r in tracked if _is_backend_source(r)]
    source_bytes = _load_bytes_map(root, targets) if raw_map is None else raw_map
    rows: list[tuple[str, list[str]]] = []
    for rel in targets:
        raw = source_bytes.get(rel)
        hits = _native_hits_for_bytes(raw) if raw is not None else []
        if hits:
            rows.append((rel, hits))
    return rows


def _extract_valid_host(raw_url: str) -> str | None:
    try:
        host = (urlsplit(raw_url).hostname or "").lower()
    except ValueError:
        return None
    if not host or host in _LOCAL_HOSTS or DOMAIN_RE.match(host) is None:
        return None
    return host


def _is_domain_source(rel: str) -> bool:
    return rel.startswith(("backend/app/", "frontend/src/")) and rel.endswith(_DOMAIN_SUFFIXES)


def _scan_text_domains(rel: str, text: str, by_domain: dict[str, set[str]]) -> None:
    for lineno, line in enumerate(text.splitlines(), 1):
        for raw_url in URL_RE.findall(line):
            host = _extract_valid_host(raw_url)
            if host is not None:
                by_domain.setdefault(host, set()).add(f"{rel}:{lineno}")


def _collect_domains(root: Path, tracked: list[str], raw_map: Mapping[str, bytes] | None = None) -> list[tuple[str, str, list[str]]]:
    targets = [r for r in tracked if _is_domain_source(r)]
    source_bytes = _load_bytes_map(root, targets) if raw_map is None else raw_map
    by_domain: dict[str, set[str]] = {}
    for rel in targets:
        raw = source_bytes.get(rel)
        if raw is not None:
            _scan_text_domains(rel, raw.decode("utf-8", errors="ignore"), by_domain)
    return [
        (host, "active-api" if host in _ACTIVE_API_HOSTS else "link-or-metadata", sorted(by_domain[host])[:4])
        for host in sorted(by_domain)
    ]


def _string_sequence_from_assign(node: ast.Assign, target_name: str) -> list[str]:
    has_target = any(isinstance(t, ast.Name) and t.id == target_name for t in node.targets)
    if not has_target or not isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
        return []
    return [elt.value for elt in node.value.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)]


def _extract_excluded_prefixes(build_py: Path) -> list[str]:
    if not build_py.is_file():
        return []
    tree = ast.parse(build_py.read_text(encoding="utf-8", errors="ignore"))
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            out.extend(_string_sequence_from_assign(node, "EXCLUDED_PREFIXES"))
    return out


def _extract_protected_paths(root: Path) -> list[str]:
    if not (root / "backend" / "app" / "updater.py").is_file():
        return []
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)
    import _updater_policy

    mod = _updater_policy.load_updater_module(root, "_poa_ref_updater")
    protected: list[str] = []
    for const_name in ("PROTECTED_EXACT", "PROTECTED_DATA_PREFIXES"):
        val = getattr(mod, const_name, ())
        if isinstance(val, (tuple, list, set, frozenset)):
            protected.extend(f"{const_name}:{item}" for item in val if isinstance(item, str))
    return protected


def _collect_release_exclusions(root: Path) -> tuple[list[str], list[str]]:
    excluded = _extract_excluded_prefixes(root / "installer" / "build_release.py")
    protected = _extract_protected_paths(root)
    return sorted(set(excluded)), sorted(set(protected))


def _frontend_inventory(root: Path) -> tuple[list[str], list[str], list[str]]:
    fe_dir = root / "frontend"
    fe_app = fe_dir / "src" / "app"
    fe_fonts_dir = fe_app / "fonts"
    fe_pages = sorted(p.relative_to(root).as_posix() for p in fe_app.rglob("page.tsx")) if fe_app.is_dir() else []
    fe_fonts = sorted(p.relative_to(root).as_posix() for p in fe_fonts_dir.glob("*.woff2")) if fe_fonts_dir.is_dir() else []
    fe_configs = sorted(p.relative_to(root).as_posix() for p in fe_dir.glob("next.config.*")) if fe_dir.is_dir() else []
    return fe_configs, fe_pages, fe_fonts


def _append_data_and_frontend_sections(
    lines: list[str],
    data_rows: list[tuple[str, int, str, str]],
    fe_inv: tuple[list[str], list[str], list[str]],
) -> None:
    fe_configs, fe_pages, fe_fonts = fe_inv
    lines.extend(["", "## Game data tables (`backend/data/*.json`)", "", "| File | Bytes | Shape | SHA-256 (16 hex) |", "| --- | ---: | --- | --- |"])
    lines.extend(f"| `{rel}` | {size} | {count_desc} | `{sha}` |" for rel, size, count_desc, sha in data_rows)
    lines.extend([
        "",
        "## Frontend static export inventory",
        "",
        f"- Config files `{', '.join(fe_configs) or 'none'}`",
        f"- App routes `{', '.join(fe_pages) or 'none'}`",
        f"- Vendored fonts `{', '.join(fe_fonts) or 'none'}`",
    ])


def _append_security_sections(
    lines: list[str],
    native_rows: list[tuple[str, list[str]]],
    domain_rows: list[tuple[str, str, list[str]]],
    *,
    excluded: list[str],
    protected: list[str],
) -> None:
    lines.extend(["", "## Native library and OS isolation hooks", "", "| File | Hooks |", "| --- | --- |"])
    lines.extend(f"| `{rel}` | {', '.join(hits)} |" for rel, hits in native_rows)
    lines.extend(["", "## Outbound domains in application code", "", "| Domain | Category | Sample references |", "| --- | --- | --- |"])
    for host, kind, refs in domain_rows:
        ref_str = ", ".join(f"`{r}`" for r in refs)
        lines.append(f"| `{host}` | {kind} | {ref_str} |")
    lines.extend(["", "## Release archive exclusions and protected paths", "", "### `EXCLUDED_PREFIXES` (`installer/build_release.py`)", ""])
    lines.extend(f"- `{item}`" for item in excluded)
    lines.extend(["", "### Protected updater paths (`backend/app/updater.py`)", ""])
    lines.extend(f"- `{item}`" for item in protected)
    lines.append("")


def generate_markdown(root: Path) -> str:
    tracked = _tracked_files(root)
    preload = [r for r in tracked if _is_top_level_data_json(r) or _is_backend_source(r) or _is_domain_source(r)]
    raw_map = _load_bytes_map(root, preload)
    groups = Counter(rel.split("/", 1)[0] if "/" in rel else "(root)" for rel in tracked)
    lines: list[str] = [
        "# Path of Assistant Reference",
        "",
        "Generated deterministically by `scripts/gen_reference.py` as a build artifact. Do not commit to git.",
        "Run `python scripts/gen_reference.py --write` to generate locally.",
        "",
        "## Tracked file counts",
        "",
        f"Total tracked files `{len(tracked)}`.",
        "",
        "| Area | Files |",
        "| --- | ---: |",
    ]
    lines.extend(f"| `{area}` | {groups[area]} |" for area in sorted(groups))
    _append_data_and_frontend_sections(lines, _collect_data_tables(root, tracked, raw_map), _frontend_inventory(root))
    excluded, protected = _collect_release_exclusions(root)
    _append_security_sections(
        lines,
        _collect_native_hooks(root, tracked, raw_map),
        _collect_domains(root, tracked, raw_map),
        excluded=excluded,
        protected=protected,
    )
    return "\n".join(lines)


def _read_out_asset(root: Path, p: Path) -> tuple[str, str]:
    return p.relative_to(root).as_posix(), p.read_text(encoding="utf-8", errors="ignore")


def _check_out_asset_text(rel: str, text: str) -> str | None:
    if "fonts.googleapis.com" in text or "fonts.gstatic.com" in text:
        return f"online Google Fonts reference found in {rel}"
    if "new EventSource(" in text:
        return f"raw EventSource call found in {rel}"
    return None


def check_frontend_out(root: Path) -> str | None:
    out_dir = root / "frontend" / "out"
    if not out_dir.is_dir():
        return f"missing built frontend output directory: {out_dir}"
    asset_paths = [p for p in sorted(out_dir.rglob("*")) if p.is_file() and p.suffix in (".js", ".css", ".html")]
    for rel, text in list(map(functools.partial(_read_out_asset, root), asset_paths)):
        err = _check_out_asset_text(rel, text)
        if err is not None:
            return err
    return None


def _is_reference_tracked(root: Path) -> bool:
    git_bin = shutil.which("git")
    if not git_bin or not (root / ".git").exists():
        return False
    return subprocess.run([git_bin, "-C", str(root), "ls-files", "--error-unmatch", "docs/REFERENCE.md"], capture_output=True, text=True, check=False).returncode == 0


def _check_drift(out_path: Path, generated: str, target_root: Path) -> int:
    if not out_path.is_file():
        print(f"DRIFT: missing {out_path}", file=sys.stderr)
        return 1
    existing = out_path.read_text(encoding="utf-8")
    if existing != generated:
        diff = "".join(difflib.unified_diff(existing.splitlines(keepends=True), generated.splitlines(keepends=True), fromfile=str(out_path), tofile="generated"))
        print(f"DRIFT detected in {out_path.name}:\n" + diff, file=sys.stderr)
        return 1
    shown = out_path.relative_to(target_root).as_posix() if out_path.is_relative_to(target_root) else str(out_path)
    print(f"REFERENCE_OK {shown}")
    return 0


def _warn_untracked_files(target_root: Path) -> None:
    untracked = _list_untracked_source_files(target_root)
    if not untracked:
        return
    sample = ", ".join(untracked[:5])
    if len(untracked) > 5:
        sample += f" (+{len(untracked) - 5} more)"
    print(
        f"WARN_UNTRACKED: {len(untracked)} untracked non-ignored file(s) omitted from git ls-files (stage with git add): {sample}",
        file=sys.stderr,
    )


def _run_check(out_path: Path, generated: str, target_root: Path, *, check_drift: bool) -> int:
    if _is_reference_tracked(target_root):
        print("FORBIDDEN_TRACKED: docs/REFERENCE.md must not be committed (git rm docs/REFERENCE.md; CI publishes dist/REFERENCE.md)", file=sys.stderr)
        return 1
    if "| invalid-json |" in generated:
        print("INVALID_DATA_JSON: one or more backend/data/*.json files failed JSON parsing", file=sys.stderr)
        return 1
    _warn_untracked_files(target_root)
    if check_drift:
        return _check_drift(out_path, generated, target_root)
    print("REFERENCE_OK")
    return 0


def _run_frontend_out_check(target_root: Path) -> int:
    err = check_frontend_out(target_root)
    if err:
        print(f"FRONTEND_OUT_FAIL: {err}", file=sys.stderr)
        return 1
    print("FRONTEND_OUT_OK")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--check-frontend-out", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    target_root = args.root.resolve()
    out_path = args.output.resolve() if args.output else (target_root / "dist" / "REFERENCE.md")
    generated = generate_markdown(target_root)

    if args.write:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(generated, encoding="utf-8", newline="\n")
        print(f"WROTE {out_path}")
    if args.check and _run_check(out_path, generated, target_root, check_drift=any((args.output is not None, args.write))) != 0:
        return 1
    if args.check_frontend_out and _run_frontend_out_check(target_root) != 0:
        return 1
    if not any((args.write, args.check, args.check_frontend_out)):
        sys.stdout.write(generated)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
