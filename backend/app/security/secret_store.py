"""Owner-only file writes and OS-protected Gemini API key storage (zero external packages)."""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import secrets
import sys
import threading
import time
from pathlib import Path

from pydantic import TypeAdapter

from app.security._os_keyrings import (
    bind_ctypes_sigs,
    dpapi_transform,
    libsecret_delete,
    libsecret_read,
    libsecret_write,
    load_windll,
    macos_keychain_delete,
    macos_keychain_read,
    macos_keychain_write,
)

logger = logging.getLogger(__name__)

_DICT_ADAPTER: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])
_SECRET_IO_LOCK = threading.RLock()
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_SETTINGS_FILE = _REPO_ROOT / "backend" / "data" / "app_settings.json"
_KEY_FILENAME = "gemini_key"
_LEGACY_SETTING_KEY = "gemini_api_key"
_DPAPI_PREFIX = "dpapi-v1:"

_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SDDL_REVISION_1 = 1
_SE_FILE_OBJECT = 1
_DACL_INFO = 0x00000004
_PROTECTED_DACL_INFO = 0x80000000
_C_VOID_P_PTR = ctypes.POINTER(ctypes.c_void_p)
_C_UINT32_PTR = ctypes.POINTER(ctypes.c_uint32)
_C_INT_PTR = ctypes.POINTER(ctypes.c_int)
_WIN_K32_SPECS: tuple[tuple[str, tuple[object, ...], object], ...] = (
    ("GetCurrentProcess", (), ctypes.c_void_p),
    ("CloseHandle", (ctypes.c_void_p,), ctypes.c_int),
    ("LocalFree", (ctypes.c_void_p,), ctypes.c_void_p),
)
_WIN_ADV_SPECS: tuple[tuple[str, tuple[object, ...], object], ...] = (
    ("OpenProcessToken", (ctypes.c_void_p, ctypes.c_uint32, _C_VOID_P_PTR), ctypes.c_int),
    ("GetTokenInformation", (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, _C_UINT32_PTR), ctypes.c_int),
    ("ConvertSidToStringSidW", (ctypes.c_void_p, _C_VOID_P_PTR), ctypes.c_int),
    ("ConvertStringSecurityDescriptorToSecurityDescriptorW", (ctypes.c_wchar_p, ctypes.c_uint32, _C_VOID_P_PTR, _C_UINT32_PTR), ctypes.c_int),
    ("GetSecurityDescriptorDacl", (ctypes.c_void_p, _C_INT_PTR, _C_VOID_P_PTR, _C_INT_PTR), ctypes.c_int),
    ("SetNamedSecurityInfoW", (ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p), ctypes.c_uint32),
)


def _bind_win_acl_apis(windll: object) -> tuple[ctypes.CDLL, ctypes.CDLL] | None:
    k32: object = getattr(windll, "kernel32", None)
    adv: object = getattr(windll, "advapi32", None)
    if not isinstance(k32, ctypes.CDLL) or not isinstance(adv, ctypes.CDLL):
        return None
    bind_ctypes_sigs(k32, _WIN_K32_SPECS)
    bind_ctypes_sigs(adv, _WIN_ADV_SPECS)
    return k32, adv


def _sid_pointer_to_string(k32: ctypes.CDLL, adv: ctypes.CDLL, sid_ptr: int) -> str | None:
    str_ptr = ctypes.c_void_p()
    try:
        ok = int(adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_ptr)))
        return ctypes.wstring_at(str_ptr.value) if ok and str_ptr.value else None
    finally:
        if str_ptr.value:
            k32.LocalFree(str_ptr)


def _extract_token_user_sid(k32: ctypes.CDLL, adv: ctypes.CDLL, tok: ctypes.c_void_p) -> str | None:
    needed = ctypes.c_uint32(0)
    adv.GetTokenInformation(tok, _TOKEN_USER, None, 0, ctypes.byref(needed))
    if needed.value < ctypes.sizeof(ctypes.c_void_p):
        return None
    buf = ctypes.create_string_buffer(needed.value)
    if not int(adv.GetTokenInformation(tok, _TOKEN_USER, buf, needed.value, ctypes.byref(needed))):
        return None
    sid_ptr = ctypes.c_void_p.from_buffer(buf).value
    return _sid_pointer_to_string(k32, adv, sid_ptr) if sid_ptr else None


def _current_user_sid(k32: ctypes.CDLL, adv: ctypes.CDLL) -> str | None:
    tok = ctypes.c_void_p()
    if not int(adv.OpenProcessToken(k32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(tok))):
        return None
    try:
        return _extract_token_user_sid(k32, adv, tok)
    finally:
        if tok.value:
            k32.CloseHandle(tok)


def _extract_dacl_ptr(adv: ctypes.CDLL, sd_ptr: ctypes.c_void_p) -> ctypes.c_void_p | None:
    present = ctypes.c_int(0)
    defaulted = ctypes.c_int(0)
    dacl_ptr = ctypes.c_void_p()
    ok = int(adv.GetSecurityDescriptorDacl(sd_ptr, ctypes.byref(present), ctypes.byref(dacl_ptr), ctypes.byref(defaulted)))
    return dacl_ptr if ok and present.value and dacl_ptr.value else None


def _apply_sddl_dacl(k32: ctypes.CDLL, adv: ctypes.CDLL, path: Path, sddl: str) -> bool:
    sd_ptr = ctypes.c_void_p()
    if not int(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, _SDDL_REVISION_1, ctypes.byref(sd_ptr), None)):
        return False
    try:
        dacl_ptr = _extract_dacl_ptr(adv, sd_ptr)
        if dacl_ptr is None:
            return False
        err = int(adv.SetNamedSecurityInfoW(str(path), _SE_FILE_OBJECT, _DACL_INFO | _PROTECTED_DACL_INFO, None, None, dacl_ptr, None))
        return err == 0
    finally:
        if sd_ptr.value:
            k32.LocalFree(sd_ptr)


def _open_win_acl_apis() -> tuple[ctypes.CDLL, ctypes.CDLL] | None:
    if sys.platform != "win32":
        return None
    windll = load_windll()
    return _bind_win_acl_apis(windll) if windll is not None else None


def _apply_windows_owner_dacl(path: Path) -> bool:
    """Restrict a Windows file's DACL to the current user account with inheritance disabled."""
    apis = _open_win_acl_apis()
    if apis is None:
        return False
    k32, adv = apis
    sid = _current_user_sid(k32, adv)
    return _apply_sddl_dacl(k32, adv, path, f"D:P(A;;FA;;;{sid})") if sid else False


def _chmod_owner_only(path: Path) -> None:
    try:
        os.chmod(str(path), 0o600)
    except OSError as exc:
        logger.debug("chmod 0600 skipped on %s: %s", path, exc)


def _replace_owner_only_tmp(tmp: Path, target: Path) -> None:
    attempts = 20 if sys.platform == "win32" else 1
    for attempt in range(attempts):
        try:
            os.replace(str(tmp), str(target))
            return
        except PermissionError as exc:
            winerr: object = getattr(exc, "winerror", None)
            if sys.platform != "win32" or winerr not in (5, 32) or attempt + 1 >= attempts:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.005)


def write_owner_only_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes with 0600 permissions on POSIX and owner-only DACL on Windows."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), flags, 0o600)
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        tmp.unlink(missing_ok=True)
        raise
    os.close(fd)
    _chmod_owner_only(tmp)
    if sys.platform == "win32" and not _apply_windows_owner_dacl(tmp):
        tmp.unlink(missing_ok=True)
        raise PermissionError(f"Could not apply owner-only DACL to {tmp}")
    with _SECRET_IO_LOCK:
        _replace_owner_only_tmp(tmp, target)
        if sys.platform == "win32" and not _apply_windows_owner_dacl(target):
            raise PermissionError(f"Could not apply owner-only DACL to {target}")


def _use_os_keyring(settings_file: Path) -> bool:
    try:
        return settings_file.resolve() == _DEFAULT_SETTINGS_FILE.resolve()
    except OSError:
        return False


def _key_file_path(settings_file: Path) -> Path:
    return settings_file.parent / _KEY_FILENAME


def _read_settings_dict(settings_file: Path) -> dict[str, object]:
    try:
        parsed: object = json.loads(settings_file.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return {}
        return _DICT_ADAPTER.validate_python(parsed)
    except (OSError, ValueError):
        return {}


def _read_legacy_plaintext_key(settings_file: Path) -> str:
    raw = _read_settings_dict(settings_file).get(_LEGACY_SETTING_KEY)
    return raw.strip() if isinstance(raw, str) else ""


def _scrub_legacy_plaintext_key(settings_file: Path) -> None:
    data = _read_settings_dict(settings_file)
    if _LEGACY_SETTING_KEY not in data:
        return
    data.pop(_LEGACY_SETTING_KEY)
    write_owner_only_bytes(settings_file, json.dumps(data, indent=2).encode("utf-8"))


def _decrypt_dpapi_text(raw: str) -> str:
    if sys.platform != "win32":
        return ""
    try:
        cipher = base64.b64decode(raw[len(_DPAPI_PREFIX) :], validate=True)
    except ValueError:
        return ""
    plain = dpapi_transform(cipher, encrypt=False)
    return plain.decode("utf-8", errors="ignore").strip() if plain else ""


def _read_key_file(settings_file: Path) -> str:
    kf = _key_file_path(settings_file)
    if not kf.is_file():
        return ""
    try:
        raw = kf.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return _decrypt_dpapi_text(raw) if raw.startswith(_DPAPI_PREFIX) else raw


def _write_key_file(settings_file: Path, secret: str) -> None:
    kf = _key_file_path(settings_file)
    payload = secret.encode("utf-8")
    if sys.platform == "win32":
        cipher = dpapi_transform(payload, encrypt=True)
        if cipher is not None:
            payload = (_DPAPI_PREFIX + base64.b64encode(cipher).decode("ascii")).encode("ascii")
        else:
            logger.warning("Windows DPAPI unavailable; storing Gemini key with owner-only ACL fallback.")
    else:
        logger.warning("OS keyring unavailable; storing Gemini key in owner-only fallback file.")
    write_owner_only_bytes(kf, payload)


def _read_os_backend(settings_file: Path) -> str:
    if not _use_os_keyring(settings_file):
        return ""
    if sys.platform == "darwin":
        return macos_keychain_read()
    if sys.platform.startswith("linux"):
        return libsecret_read()
    return ""


def _write_os_backend(settings_file: Path, secret: str) -> bool:
    if not _use_os_keyring(settings_file):
        return False
    if sys.platform == "darwin":
        return macos_keychain_write(secret)
    if sys.platform.startswith("linux"):
        return libsecret_write(secret)
    return False


def _delete_os_backend(settings_file: Path) -> bool:
    if not _use_os_keyring(settings_file):
        return True
    if sys.platform == "darwin":
        return bool(macos_keychain_delete())
    if sys.platform.startswith("linux"):
        return bool(libsecret_delete())
    return True


def _save_gemini_api_key_locked(api_key: str | None, settings_file: Path) -> None:
    cleaned = (api_key or "").strip()
    if not cleaned:
        if not _delete_os_backend(settings_file):
            logger.warning("OS keyring entry could not be cleared during Gemini key deletion.")
        _key_file_path(settings_file).unlink(missing_ok=True)
        _scrub_legacy_plaintext_key(settings_file)
        return
    if _write_os_backend(settings_file, cleaned):
        _key_file_path(settings_file).unlink(missing_ok=True)
    else:
        _write_key_file(settings_file, cleaned)
        if not _delete_os_backend(settings_file):
            logger.warning("Could not remove stale OS keyring entry after fallback write.")
    _scrub_legacy_plaintext_key(settings_file)


def load_gemini_api_key(settings_file: Path) -> str:
    """Load the Gemini API key from OS protection or owner-only file, migrating any legacy JSON key."""
    with _SECRET_IO_LOCK:
        protected = _read_os_backend(settings_file) or _read_key_file(settings_file)
        if protected:
            _scrub_legacy_plaintext_key(settings_file)
            return protected
        legacy = _read_legacy_plaintext_key(settings_file)
        if legacy:
            _save_gemini_api_key_locked(legacy, settings_file)
            return legacy
        return ""


def save_gemini_api_key(api_key: str | None, settings_file: Path) -> None:
    """Store or delete the Gemini API key outside app_settings.json using OS-native protection."""
    with _SECRET_IO_LOCK:
        _save_gemini_api_key_locked(api_key, settings_file)
