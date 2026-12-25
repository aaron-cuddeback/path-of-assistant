"""Deterministic reference inventory generator and drift checker for path-of-assistant."""

from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "REFERENCE.md"

NATIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ctypes", re.compile(r"\bctypes\.(?:CDLL|WinDLL|windll|Structure|create_unicode_buffer)\b")),
    ("win32_api", re.compile(r"\b(?:user32|kernel32|CreateJobObjectW|AssignProcessToJobObject|IsProcessInJob)\b")),
    ("linux_sandbox", re.compile(r"\b(?:unshare|prctl|umount2|libc\.mount|setrlimit)\b")),
    ("luajit", re.compile(r"\b(?:libluajit|lua51\.dll|luaL_newstate|luaL_loadbuffer)\b")),
)
URL_RE = re.compile(r"https?://[^\s'\"`<>)\]},;]+")
SKIP_DIRS = frozenset({".git", "node_modules", ".next", "out", ".venv", "__pycache__", "dist", ".pytest_cache"})


def _tracked_files(root: Path) -> list[str]:
    git_dir = root / ".git"
    git_bin = shutil.which("git")
    if git_dir.exists() and git_bin:
        proc = subprocess.run(
            [git_bin, "-C", str(root), "ls-files"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            base_files = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
            extra = subprocess.run(
                [git_bin, "-C", str(root), "ls-files", "--others", "--exclude-standard", "--", "backend/data/*.json"],
                capture_output=True,
                text=True,
                check=False,
            )
            if extra.returncode == 0:
                base_files.update(
                    rel
                    for line in extra.stdout.splitlines()
                    if (rel := line.strip()).startswith("backend/data/") and "/" not in rel[len("backend/data/") :]
                )
            return sorted(base_files)
    files: list[str] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        files.append(p.relative_to(root).as_posix())
    return sorted(files)


def _json_record_count(data: object) -> str:
    if isinstance(data, dict):
        if "nodes" in data and isinstance(data["nodes"], (dict, list)):
            return f"{len(data)} keys ({len(data['nodes'])} nodes)"
        return f"{len(data)} keys"
    if isinstance(data, list):
        return f"{len(data)} items"
    return type(data).__name__


def _collect_data_tables(root: Path, tracked: list[str]) -> list[tuple[str, int, str, str]]:
    rows: list[tuple[str, int, str, str]] = []
    data_rels = sorted(
        rel for rel in tracked if rel.startswith("backend/data/") and rel.endswith(".json") and "/" not in rel[len("backend/data/") :]
    )
    for rel in data_rels:
        p = root / rel
        if not p.is_file():
            continue
        raw = p.read_bytes().replace(b"\r\n", b"\n")
        sha = hashlib.sha256(raw).hexdigest()[:16]
        try:
            parsed: object = json.loads(raw.decode("utf-8"))
            count_desc = _json_record_count(parsed)
        except ValueError:
            count_desc = "invalid-json"
        rows.append((rel, len(raw), count_desc, sha))
    return rows


def _collect_native_hooks(root: Path, tracked: list[str]) -> list[tuple[str, list[str]]]:
    rows: list[tuple[str, list[str]]] = []
    for rel in tracked:
        if not rel.startswith("backend/") or not rel.endswith(".py"):
            continue
        if "/tests/" in f"/{rel}":
            continue
        p = root / rel
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        hits = [label for label, rx in NATIVE_PATTERNS if rx.search(text)]
        if hits:
            rows.append((rel, hits))
    return rows


DOMAIN_RE = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")


def _collect_domains(root: Path, tracked: list[str]) -> list[tuple[str, str, list[str]]]:
    by_domain: dict[str, set[str]] = {}
    for rel in tracked:
        if not rel.startswith(("backend/app/", "frontend/src/")):
            continue
        p = root / rel
        if not p.is_file() or p.suffix not in (".py", ".ts", ".tsx", ".js", ".jsx", ".lua"):
            continue
        for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            for raw_url in URL_RE.findall(line):
                try:
                    host = (urlsplit(raw_url).hostname or "").lower()
                except ValueError:
                    continue
                if not host or host in ("127.0.0.1", "localhost", "0.0.0.0"):
                    continue
                if not DOMAIN_RE.match(host):
                    continue
                by_domain.setdefault(host, set()).add(f"{rel}:{lineno}")
    rows: list[tuple[str, str, list[str]]] = []
    for host in sorted(by_domain):
        refs = sorted(by_domain[host])
        kind = "active-api" if host in ("generativelanguage.googleapis.com", "www.poe2wiki.net", "poe2wiki.net") else "link-or-metadata"
        rows.append((host, kind, refs[:4]))
    return rows


def _collect_release_exclusions(root: Path) -> tuple[list[str], list[str]]:
    build_py = root / "installer" / "build_release.py"
    updater_py = root / "backend" / "app" / "updater.py"
    excluded: list[str] = []
    protected: list[str] = []
    if build_py.is_file():
        tree = ast.parse(build_py.read_text(encoding="utf-8", errors="ignore"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "EXCLUDED_PREFIXES":
                        if isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
                            for elt in node.value.elts:
                                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                    excluded.append(elt.value)
    if updater_py.is_file():
        spec = importlib.util.spec_from_file_location("_poa_ref_updater", updater_py)
        if spec is not None and spec.loader is not None:
            saved_path = list(sys.path)
            saved_bytecode = sys.dont_write_bytecode
            saved_mods = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
            try:
                sys.dont_write_bytecode = True
                for k in list(saved_mods):
                    del sys.modules[k]
                sys.path.insert(0, str(root / "backend"))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                for const_name in ("PROTECTED_EXACT", "PROTECTED_DATA_PREFIXES"):
                    val = getattr(mod, const_name, ())
                    if isinstance(val, (tuple, list, set, frozenset)):
                        for item in val:
                            if isinstance(item, str):
                                protected.append(f"{const_name}:{item}")
            finally:
                sys.dont_write_bytecode = saved_bytecode
                sys.path[:] = saved_path
                for k in list(sys.modules):
                    if k == "app" or k.startswith("app."):
                        del sys.modules[k]
                sys.modules.update(saved_mods)
    return sorted(set(excluded)), sorted(set(protected))


def generate_markdown(root: Path) -> str:
    tracked = _tracked_files(root)
    groups: Counter[str] = Counter()
    for rel in tracked:
        top = rel.split("/", 1)[0] if "/" in rel else "(root)"
        groups[top] += 1

    data_rows = _collect_data_tables(root, tracked)
    native_rows = _collect_native_hooks(root, tracked)
    domain_rows = _collect_domains(root, tracked)
    excluded, protected = _collect_release_exclusions(root)

    fe_app = root / "frontend" / "src" / "app"
    fe_pages = sorted(p.relative_to(root).as_posix() for p in fe_app.rglob("page.tsx")) if fe_app.is_dir() else []
    fe_fonts_dir = fe_app / "fonts"
    fe_fonts = sorted(p.relative_to(root).as_posix() for p in fe_fonts_dir.glob("*.woff2")) if fe_fonts_dir.is_dir() else []
    fe_configs = sorted(p.relative_to(root).as_posix() for p in (root / "frontend").glob("next.config.*")) if (root / "frontend").is_dir() else []

    lines: list[str] = [
        "# Path of Assistant Reference",
        "",
        "Generated deterministically by `scripts/gen_reference.py`. Do not edit by hand.",
        "Run `python scripts/gen_reference.py --check` to detect drift.",
        "",
        "## Tracked file counts",
        "",
        f"Total tracked files `{len(tracked)}`.",
        "",
        "| Area | Files |",
        "| --- | ---: |",
    ]
    for area in sorted(groups):
        lines.append(f"| `{area}` | {groups[area]} |")

    lines.extend([
        "",
        "## Game data tables (`backend/data/*.json`)",
        "",
        "| File | Bytes | Shape | SHA-256 (16 hex) |",
        "| --- | ---: | --- | --- |",
    ])
    for rel, size, count_desc, sha in data_rows:
        lines.append(f"| `{rel}` | {size} | {count_desc} | `{sha}` |")

    lines.extend([
        "",
        "## Frontend static export inventory",
        "",
        f"- Config files `{', '.join(fe_configs) or 'none'}`",
        f"- App routes `{', '.join(fe_pages) or 'none'}`",
        f"- Vendored fonts `{', '.join(fe_fonts) or 'none'}`",
        "",
        "## Native library and OS isolation hooks",
        "",
        "| File | Hooks |",
        "| --- | --- |",
    ])
    for rel, hits in native_rows:
        lines.append(f"| `{rel}` | {', '.join(hits)} |")

    lines.extend([
        "",
        "## Outbound domains in application code",
        "",
        "| Domain | Category | Sample references |",
        "| --- | --- | --- |",
    ])
    for host, kind, refs in domain_rows:
        ref_str = ", ".join(f"`{r}`" for r in refs)
        lines.append(f"| `{host}` | {kind} | {ref_str} |")

    lines.extend([
        "",
        "## Release archive exclusions and protected paths",
        "",
        "### `EXCLUDED_PREFIXES` (`installer/build_release.py`)",
        "",
    ])
    for item in excluded:
        lines.append(f"- `{item}`")

    lines.extend([
        "",
        "### Protected updater paths (`backend/app/updater.py`)",
        "",
    ])
    for item in protected:
        lines.append(f"- `{item}`")

    lines.append("")
    return "\n".join(lines)


def check_frontend_out(root: Path) -> str | None:
    out_dir = root / "frontend" / "out"
    if not out_dir.is_dir():
        return f"missing built frontend output directory: {out_dir}"
    for p in sorted(out_dir.rglob("*")):
        if not p.is_file() or p.suffix not in (".js", ".css", ".html"):
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        rel = p.relative_to(root).as_posix()
        if "fonts.googleapis.com" in text or "fonts.gstatic.com" in text:
            return f"online Google Fonts reference found in {rel}"
        if "new EventSource(" in text:
            return f"raw EventSource call found in {rel}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--check-frontend-out", action="store_true")
    args = parser.parse_args()

    target_root = args.root.resolve()
    out_path = args.output.resolve() if args.output else (target_root / "docs" / "REFERENCE.md")
    generated = generate_markdown(target_root)

    if args.write:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(generated, encoding="utf-8", newline="\n")
        print(f"WROTE {out_path}")

    if args.check:
        if not out_path.is_file():
            print(f"DRIFT: missing {out_path}", file=sys.stderr)
            return 1
        existing = out_path.read_text(encoding="utf-8")
        if existing != generated:
            diff = "".join(
                difflib.unified_diff(
                    existing.splitlines(keepends=True),
                    generated.splitlines(keepends=True),
                    fromfile=str(out_path),
                    tofile="generated",
                )
            )
            print("DRIFT detected in docs/REFERENCE.md:\n" + diff, file=sys.stderr)
            return 1
        print(f"REFERENCE_OK {out_path.relative_to(target_root).as_posix()}")

    if args.check_frontend_out:
        err = check_frontend_out(target_root)
        if err:
            print(f"FRONTEND_OUT_FAIL: {err}", file=sys.stderr)
            return 1
        print("FRONTEND_OUT_OK")

    if not args.write and not args.check and not args.check_frontend_out:
        sys.stdout.write(generated)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
