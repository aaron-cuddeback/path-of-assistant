"""Local PoB2 XML file discovery, OS Documents resolution, and safe remote fetch helpers."""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Protocol, TypeGuard, runtime_checkable
from urllib.parse import urlparse

from app._pob_xml_types import LocalBuildDict, as_float, is_obj_tuple


class _HeadersLike(Protocol):
    def get(self, key: str, /) -> str | None: ...


class _HttpResponseLike(Protocol):
    @property
    def status_code(self) -> int: ...

    @property
    def headers(self) -> _HeadersLike: ...

    def raise_for_status(self) -> object: ...
    def aiter_bytes(self) -> AsyncIterator[bytes]: ...


@runtime_checkable
class _CallableObj(Protocol):
    def __call__(self, *args: object) -> object: ...


def _is_callable_obj(val: object) -> TypeGuard[_CallableObj]:
    return callable(val)


_POB_FOLDER_NAMES = ("Path of Building (PoE2)", "Path of Building Community (PoE2)")
_DOC_SUBDIRS = ("Documents", "OneDrive/Documents", "Belgeler", "OneDrive/Belgeler")
_WINREG_SHELL_KEYS = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
)


def _strip_www(hostname: str) -> str:
    return hostname[4:] if hostname.startswith("www.") else hostname


def _format_allowed_raw_url(host: str, path: str) -> str:
    parts = path.strip("/").split("/")
    if host == "pobb.in":
        if not parts[0]:
            raise ValueError("Invalid pobb.in link.")
        return f"https://pobb.in/{parts[0]}/raw"
    if not parts[-1]:
        raise ValueError("Invalid pastebin.com link.")
    return f"https://pastebin.com/raw/{parts[-1]}"


def build_fetch_url(raw: str, allowed_hosts: set[str]) -> str:
    parsed = urlparse(raw)
    host = _strip_www((parsed.hostname or "").lower())
    if parsed.scheme != "https" or host not in allowed_hosts:
        raise ValueError("Only pobb.in and pastebin.com links are supported.")
    return _format_allowed_raw_url(host, parsed.path)


def _check_response_headers(resp: _HttpResponseLike, max_bytes: int) -> None:
    if resp.status_code in (301, 302, 303, 307, 308):
        raise ValueError("The PoB2 link returned a redirect and was rejected.")
    resp.raise_for_status()
    content_length = resp.headers.get("content-length")
    if content_length and int(content_length) > max_bytes:
        raise ValueError("The PoB2 link returned an unexpectedly large response.")


async def read_limited_response(resp: _HttpResponseLike, max_bytes: int) -> str:
    _check_response_headers(resp, max_bytes)
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("The PoB2 link returned an unexpectedly large response.")
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def _invoke_shell_docs() -> str:
    import ctypes

    buf = ctypes.create_unicode_buffer(260)
    windll: object = getattr(ctypes, "windll", None)
    shell32: object = getattr(windll, "shell32", None)
    sh_get: object = getattr(shell32, "SHGetFolderPathW", None)
    if _is_callable_obj(sh_get) and sh_get(None, 5, None, 0, buf) == 0:
        return str(buf.value)
    return ""


def _query_windows_shell_docs() -> Path | None:
    try:
        raw = _invoke_shell_docs()
        return Path(raw) if raw else None
    except (ImportError, OSError, AttributeError, ValueError):
        return None


def _enter_winreg_key(key_ctx: object, query_val: object) -> object:
    enter: object = getattr(key_ctx, "__enter__", None)
    exit_fn: object = getattr(key_ctx, "__exit__", None)
    if not _is_callable_obj(enter) or not _is_callable_obj(exit_fn):
        return None
    key = enter()
    try:
        return query_val(key, "Personal") if _is_callable_obj(query_val) else None
    finally:
        exit_fn(None, None, None)


def _read_winreg_value(key_ctx: object, query_val: object) -> object:
    raw_pair = _enter_winreg_key(key_ctx, query_val)
    return raw_pair[0] if is_obj_tuple(raw_pair) and raw_pair else None


def _open_winreg_personal(subkey: str) -> object:
    if sys.platform != "win32":
        return None
    import winreg

    open_key: object = getattr(winreg, "OpenKey", None)
    hkcu: object = getattr(winreg, "HKEY_CURRENT_USER", None)
    query_val: object = getattr(winreg, "QueryValueEx", None)
    if not _is_callable_obj(open_key) or hkcu is None:
        return None
    return _read_winreg_value(open_key(hkcu, subkey), query_val)


def _query_winreg_personal(subkey: str) -> Path | None:
    try:
        val = _open_winreg_personal(subkey)
        return Path(os.path.expandvars(str(val))) if val else None
    except (ImportError, OSError, AttributeError, ValueError):
        return None


def _winreg_personal_dirs() -> list[Path]:
    parsed = [_query_winreg_personal(subkey) for subkey in _WINREG_SHELL_KEYS]
    return [d for d in parsed if d is not None]


def windows_documents_dirs(platform_name: str) -> list[Path]:
    if platform_name != "win32":
        return []
    shell_dir = _query_windows_shell_docs()
    lead = [shell_dir] if shell_dir is not None else []
    return [*lead, *_winreg_personal_dirs()]


def _is_allowed_xml_path(
    resolved: Path,
    allowed_dirs: Sequence[Path] | None,
    allowed_files: Sequence[Path] | None,
) -> bool:
    if allowed_dirs is None and allowed_files is None:
        return True
    in_dir = any(resolved.is_relative_to(d.resolve()) for d in (allowed_dirs or ()))
    in_file = any(resolved == f.resolve() for f in (allowed_files or ()))
    return in_dir or in_file


def read_existing_file(
    raw_path: object,
    *,
    allowed_dirs: Sequence[Path] | None = None,
    allowed_files: Sequence[Path] | None = None,
    max_bytes: int = 20 * 1024 * 1024,
) -> str | None:
    if not raw_path:
        return None
    path = Path(str(raw_path))
    if path.is_symlink() or path.suffix.lower() != ".xml" or not path.is_file():
        return None
    resolved = path.resolve()
    if not _is_allowed_xml_path(resolved, allowed_dirs, allowed_files):
        return None
    try:
        return resolved.read_text(encoding="utf-8", errors="replace") if resolved.stat().st_size <= max_bytes else None
    except OSError:
        return None


def _resolve_xdg_raw_path(raw: str, home: Path) -> Path | None:
    if raw.startswith("$HOME/"):
        return home / raw[len("$HOME/") :]
    if raw == "$HOME":
        return home
    return Path(os.path.expandvars(raw)).expanduser() if raw else None


def _parse_xdg_docs_line(line: str, home: Path) -> Path | None:
    stripped = line.strip()
    if not stripped.startswith("XDG_DOCUMENTS_DIR="):
        return None
    raw = stripped.split("=", 1)[1].strip().strip('"').strip("'")
    return _resolve_xdg_raw_path(raw, home)


def _read_user_dirs_lines(user_dirs: Path) -> list[str]:
    if not user_dirs.is_file():
        return []
    try:
        return user_dirs.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []


def _collect_xdg_docs(lines: Sequence[str], home: Path) -> list[Path]:
    out: list[Path] = []
    for line in lines:
        path = _parse_xdg_docs_line(line, home)
        if path is not None:
            out.append(path)
    return out


def linux_documents_dirs(platform_name: str) -> list[Path]:
    if platform_name == "win32":
        return []
    home = Path.home()
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    return _collect_xdg_docs(_read_user_dirs_lines(xdg_config / "user-dirs.dirs"), home)


def _append_pob_folders(target: list[Path], docs_dir: Path) -> None:
    for folder in _POB_FOLDER_NAMES:
        target.append(docs_dir / folder / "Builds")


def _append_appdata_dirs(dirs: list[Path]) -> None:
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(Path(appdata) / "Path of Building Community (PoE2)" / "Builds")
        dirs.append(Path(appdata) / "Path of Building (PoE2)" / "Builds")


def _base_home_build_dirs(home: Path) -> list[Path]:
    dirs: list[Path] = []
    userprofile = os.environ.get("USERPROFILE")
    base_homes = [home, Path(userprofile)] if userprofile else [home]
    for base in base_homes:
        for docs_sub in _DOC_SUBDIRS:
            _append_pob_folders(dirs, base / docs_sub)
    _append_appdata_dirs(dirs)
    return dirs


def _unix_program_dirs(home: Path, flatpak_data: Path) -> list[Path]:
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    from app.pob_engine import find_pob2_install

    program_dirs = [d / "RustyPathOfBuilding2" for d in (flatpak_data, xdg_data, home / ".local" / "share")]
    installed = find_pob2_install()
    if installed is not None:
        program_dirs.append(installed)
    return program_dirs


def _unix_build_dirs(home: Path, platform_name: str) -> list[Path]:
    if platform_name == "win32":
        return []
    flatpak_data = home / ".var" / "app" / "community.pathofbuilding.PathOfBuilding" / "data"
    user = os.environ.get("USER") or home.name
    dirs: list[Path] = []
    for program_dir in _unix_program_dirs(home, flatpak_data):
        dirs.append(program_dir / "userdata" / "Path of Building (PoE2)" / "Builds")
        dirs.append(program_dir / "Builds")
    _append_pob_folders(dirs, flatpak_data)
    _append_pob_folders(dirs, home / ".wine" / "drive_c" / "users" / user / "Documents")
    return dirs


def _collect_candidate_build_dirs(
    platform_name: str,
    win_docs: Sequence[Path],
    linux_docs: Sequence[Path],
) -> list[Path]:
    home = Path.home()
    dirs: list[Path] = []
    custom_dir = os.environ.get("POB2_BUILDS_DIR", "").strip()
    if custom_dir:
        dirs.append(Path(os.path.expandvars(custom_dir)).expanduser())
    if platform_name == "darwin":
        dirs.append(home / "Library" / "Application Support" / "Path of Building (PoE2)" / "Builds")
    for docs_dir in (*win_docs, *linux_docs):
        _append_pob_folders(dirs, docs_dir)
    dirs.extend(_base_home_build_dirs(home))
    dirs.extend(_unix_build_dirs(home, platform_name))
    return dirs


def _list_xml_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return list(directory.rglob("*.xml"))


def _build_file_entry(xml_file: Path, seen: set[str]) -> LocalBuildDict | None:
    resolved = str(xml_file.resolve())
    if resolved in seen:
        return None
    seen.add(resolved)
    return LocalBuildDict({
        "name": xml_file.stem,
        "path": resolved,
        "modified_at": xml_file.stat().st_mtime,
    })


def _unique_build_entries(xml_files: Sequence[Path]) -> list[LocalBuildDict]:
    seen: set[str] = set()
    entries: list[LocalBuildDict] = []
    for xml_file in xml_files:
        entry = _build_file_entry(xml_file, seen)
        if entry is not None:
            entries.append(entry)
    return entries


def collect_local_pob2_builds(
    platform_name: str,
    win_docs: Sequence[Path],
    linux_docs: Sequence[Path],
) -> list[LocalBuildDict]:
    xml_files: list[Path] = []
    for directory in _collect_candidate_build_dirs(platform_name, win_docs, linux_docs):
        xml_files.extend(_list_xml_files(directory))
    entries = _unique_build_entries(xml_files)
    entries.sort(key=lambda x: as_float(x.get("modified_at")) or 0.0, reverse=True)
    return entries
