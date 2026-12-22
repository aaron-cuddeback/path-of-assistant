"""Build Windows, Linux & macOS release assets for Path of Assistant:

1. dist/PathOfAssistant-win.zip       (app files + prebuilt frontend/out, used by the in-app updater)
2. dist/PathOfAssistant-Setup.exe     (one-click Inno Setup installer, when ISCC.exe is available)
3. dist/PathOfAssistant-linux.tar.gz  (Linux bundle + prebuilt frontend/out with executable .sh scripts)
4. dist/PathOfAssistant-macos.tar.gz  (macOS bundle + prebuilt frontend/out with executable .sh scripts)

Usage:
    python installer/build_release.py                      # builds assets for the current OS
    python installer/build_release.py --platform linux     # builds PathOfAssistant-linux.tar.gz
    python installer/build_release.py --platform macos     # builds PathOfAssistant-macos.tar.gz
    python installer/build_release.py --platform all       # builds Windows, Linux and macOS archives
    python installer/build_release.py --build-frontend     # builds frontend/out first
    python installer/build_release.py --require-inno       # fail if Inno Setup (ISCC.exe) is missing
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
STAGE_ROOT = DIST_DIR / "stage"
BUNDLE_TOP_DIR = "PathOfAssistant"
ZIP_NAME = "PathOfAssistant-win.zip"
TAR_NAME = "PathOfAssistant-linux.tar.gz"
MACOS_TAR_NAME = "PathOfAssistant-macos.tar.gz"

sys.path.insert(0, str(ROOT / "backend"))
from app.updater import is_protected_path  # noqa: E402

_VERSION_RE = re.compile(r'^\s*version="([^"]+)"', re.MULTILINE)

# Repo paths not needed at runtime (website, CI, drafts, promotional media).
EXCLUDED_PREFIXES = (
    "docs/",
    "drafts/",
    "promo/",
    ".github/",
    ".claude/",
    ".agents/",
    ".quarantine/",
    ".playwright-mcp/",
    "dist/",
    "tests/",
    "backend/tests/",
    "scripts/",
    "policy/",
)
EXCLUDED_EXACT = frozenset(
    {
        ".gitignore",
        ".gitattributes",
        "AGENTS.md",
        "CLAUDE.md",
        "Dockerfile",
        "docker-compose.yml",
        "glama.json",
        "backend/pyproject.toml",
        "backend/data/server_token",
        "assets/demo-thumbnail.jpg",
        "assets/overlay-demo-thumbnail.jpg",
        "assets/install-thumbnail.jpg",
        "assets/screenshot.jpg",
        "assets/path-of-assistant-demo.mp4",
        "assets/screen-overlay-raw.png",
    }
)


def read_app_version() -> str:
    main_py = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    match = _VERSION_RE.search(main_py)
    if not match:
        raise RuntimeError("Could not read app version from backend/app/main.py.")
    return match.group(1)


def _should_include_tracked(rel_posix: str) -> bool:
    if is_protected_path(rel_posix):
        return False
    if rel_posix in EXCLUDED_EXACT:
        return False
    if any(rel_posix.startswith(prefix) for prefix in EXCLUDED_PREFIXES):
        return False
    if "/__pycache__/" in f"/{rel_posix}" or rel_posix.endswith((".pyc", ".pyo")):
        return False
    return True


def _list_repo_files() -> list[str]:
    git_bin = shutil.which("git")
    if git_bin and (ROOT / ".git").exists():
        res = subprocess.run(
            [git_bin, "ls-files", "-z"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        )
        tracked = [p for p in res.stdout.decode("utf-8").split("\0") if p]
        # Also include untracked installer files and root shell launchers in case build_release.py runs before git add
        installer_dir = ROOT / "installer"
        if installer_dir.is_dir():
            for f in installer_dir.rglob("*"):
                if f.is_file():
                    rel = f.relative_to(ROOT).as_posix()
                    if rel not in tracked:
                        tracked.append(rel)
        for root_script in ("launch_app.sh", "stop_app.sh"):
            if (ROOT / root_script).is_file() and root_script not in tracked:
                tracked.append(root_script)
        return sorted(set(tracked))

    files: list[str] = []
    for f in ROOT.rglob("*"):
        if f.is_file():
            files.append(f.relative_to(ROOT).as_posix())
    return sorted(files)


def build_frontend() -> None:
    npm_bin = shutil.which("npm")
    if not npm_bin:
        raise RuntimeError("npm is not installed on PATH.")
    frontend_dir = ROOT / "frontend"
    env = {**os.environ, "NEXT_PUBLIC_API_URL": ""}
    if not (frontend_dir / "node_modules").is_dir():
        subprocess.run([npm_bin, "ci", "--no-audit", "--no-fund"], cwd=frontend_dir, env=env, check=True)
    subprocess.run([npm_bin, "run", "build"], cwd=frontend_dir, env=env, check=True)


def stage_bundle() -> tuple[Path, list[Path]]:
    frontend_out = ROOT / "frontend" / "out"
    if not (frontend_out / "index.html").is_file():
        raise RuntimeError(
            "frontend/out/index.html is missing. Run with --build-frontend or build the frontend first."
        )

    stage_dir = STAGE_ROOT / BUNDLE_TOP_DIR
    if STAGE_ROOT.exists():
        shutil.rmtree(STAGE_ROOT)
    stage_dir.mkdir(parents=True)

    staged_files: list[Path] = []
    seen: set[str] = set()

    for rel in _list_repo_files():
        if not _should_include_tracked(rel):
            continue
        src = ROOT / rel
        if not src.is_file():
            continue
        dst = stage_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        seen.add(rel)
        staged_files.append(dst)

    for f in sorted(frontend_out.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(ROOT).as_posix()
        if rel in seen or is_protected_path(rel):
            continue
        dst = stage_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
        seen.add(rel)
        staged_files.append(dst)

    return stage_dir, staged_files


def _file_bytes_for_archive(path: Path) -> bytes:
    data = path.read_bytes()
    # Ensure shell scripts always have LF line endings inside release archives, even when packaged on Windows.
    if path.suffix == ".sh":
        data = data.replace(b"\r\n", b"\n")
    return data


def create_zip(stage_dir: Path) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DIST_DIR / ZIP_NAME
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in sorted(stage_dir.rglob("*")):
            if not f.is_file():
                continue
            rel_posix = f.relative_to(stage_dir).as_posix()
            arcname = f"{BUNDLE_TOP_DIR}/{rel_posix}"
            if f.suffix == ".sh":
                info = zipfile.ZipInfo(arcname)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3  # Unix
                info.external_attr = (0o100755 & 0xFFFF) << 16
                zf.writestr(info, _file_bytes_for_archive(f))
            else:
                zf.write(f, arcname=arcname)
    return zip_path


def create_tar_gz(stage_dir: Path, tar_name: str = TAR_NAME) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    tar_path = DIST_DIR / tar_name
    if tar_path.exists():
        tar_path.unlink()

    with tarfile.open(tar_path, "w:gz", compresslevel=9) as tf:
        for f in sorted(stage_dir.rglob("*")):
            if not f.is_file():
                continue
            rel_posix = f.relative_to(stage_dir).as_posix()
            arcname = f"{BUNDLE_TOP_DIR}/{rel_posix}"
            data = _file_bytes_for_archive(f)
            info = tarfile.TarInfo(name=arcname)
            info.size = len(data)
            info.mtime = int(f.stat().st_mtime)
            info.mode = 0o755 if f.suffix == ".sh" else 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    return tar_path


def find_iscc() -> str | None:
    found = shutil.which("iscc") or shutil.which("ISCC")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if not base:
            continue
        candidate = Path(base) / "Inno Setup 6" / "ISCC.exe"
        if candidate.is_file():
            return str(candidate)
        candidate_prog = Path(base) / "Programs" / "Inno Setup 6" / "ISCC.exe"
        if candidate_prog.is_file():
            return str(candidate_prog)
    return None


def compile_inno(iscc_path: str, version: str, stage_dir: Path) -> Path:
    iss_path = ROOT / "installer" / "PathOfAssistant.iss"
    cmd = [
        iscc_path,
        f"/DMyAppVersion={version}",
        f"/DSourceDir={stage_dir}",
        f"/DOutputDir={DIST_DIR}",
        str(iss_path),
    ]
    subprocess.run(cmd, cwd=ROOT, check=True)
    exe_path = DIST_DIR / "PathOfAssistant-Setup.exe"
    if not exe_path.is_file():
        raise RuntimeError(f"Inno Setup finished without creating {exe_path}.")
    return exe_path


def main() -> int:
    if sys.platform == "win32":
        default_platform = "windows"
    elif sys.platform == "darwin":
        default_platform = "macos"
    else:
        default_platform = "linux"
    parser = argparse.ArgumentParser(description="Build Path of Assistant release assets.")
    parser.add_argument(
        "--platform",
        choices=("windows", "linux", "macos", "all"),
        default=default_platform,
        help=f"Target release assets to build (default: {default_platform}).",
    )
    parser.add_argument("--build-frontend", action="store_true", help="Run npm run build before packaging.")
    parser.add_argument("--require-inno", action="store_true", help="Fail if Inno Setup (ISCC.exe) is not found.")
    args = parser.parse_args()

    version = read_app_version()
    print(f"Building Path of Assistant v{version} release package ({args.platform})...")

    if args.build_frontend:
        print("Building static frontend...")
        build_frontend()

    stage_dir, staged_files = stage_bundle()
    print(f"Staged {len(staged_files)} files into {stage_dir}")

    if args.platform in ("linux", "all"):
        tar_path = create_tar_gz(stage_dir, TAR_NAME)
        tar_mb = tar_path.stat().st_size / (1024 * 1024)
        print(f"Created {tar_path} ({tar_mb:.2f} MB)")

    if args.platform in ("macos", "all"):
        macos_tar_path = create_tar_gz(stage_dir, MACOS_TAR_NAME)
        macos_tar_mb = macos_tar_path.stat().st_size / (1024 * 1024)
        print(f"Created {macos_tar_path} ({macos_tar_mb:.2f} MB)")

    if args.platform in ("windows", "all"):
        zip_path = create_zip(stage_dir)
        zip_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"Created {zip_path} ({zip_mb:.2f} MB)")

        iscc = find_iscc()
        if iscc:
            print(f"Compiling Inno Setup installer with {iscc}...")
            exe_path = compile_inno(iscc, version, stage_dir)
            exe_mb = exe_path.stat().st_size / (1024 * 1024)
            print(f"Created {exe_path} ({exe_mb:.2f} MB)")
        elif args.require_inno:
            print("ERROR: Inno Setup 6 (ISCC.exe) not found.", file=sys.stderr)
            return 1
        else:
            print("Note: Inno Setup (ISCC.exe) not installed locally; skipped PathOfAssistant-Setup.exe.")
            print("      Install Inno Setup 6 or run the GitHub Release workflow to build the .exe.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
