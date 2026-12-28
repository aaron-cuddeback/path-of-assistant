"""Unit tests for backend/app/security/secret_store.py."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_os_keyrings import _FakeCDLL, _FakeFunc

from app.security import _os_keyrings, secret_store


def test_write_owner_only_bytes_perms_and_error_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "nested" / "secret.txt"
    secret_store.write_owner_only_bytes(target, b"hello-secret")
    assert target.read_bytes() == b"hello-secret"
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    failing = tmp_path / "fail.txt"
    tmp_expected = failing.with_name(f".{failing.name}.{os.getpid()}.tmp")

    def _boom(_fd: int, _data: object) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(os, "write", _boom)
    with pytest.raises(OSError, match="disk full"):
        secret_store.write_owner_only_bytes(failing, b"abc")
    assert not failing.exists()
    assert not tmp_expected.exists()


def test_write_owner_only_bytes_handles_chmod_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "chmod_skip.txt"

    def _chmod_boom(_p: str, _m: int) -> None:
        raise OSError("unsupported")

    monkeypatch.setattr(os, "chmod", _chmod_boom)
    secret_store.write_owner_only_bytes(target, b"ok")
    assert target.read_bytes() == b"ok"


def test_load_save_clear_and_migration_failure_preserves_legacy_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_file = tmp_path / "app_settings.json"
    settings_file.write_text(
        json.dumps({"gemini_api_key": "  migrated-key-123  ", "ui_language": "de"}),
        encoding="utf-8",
    )

    real_write = secret_store.write_owner_only_bytes

    def _fail_key_write(target: Path, data: bytes) -> None:
        if target.name == "gemini_key":
            raise OSError("no space")
        real_write(target, data)

    monkeypatch.setattr(secret_store, "write_owner_only_bytes", _fail_key_write)
    with pytest.raises(OSError, match="no space"):
        secret_store.load_gemini_api_key(settings_file)
    assert json.loads(settings_file.read_text(encoding="utf-8"))["gemini_api_key"] == "  migrated-key-123  "

    monkeypatch.setattr(secret_store, "write_owner_only_bytes", real_write)
    loaded = secret_store.load_gemini_api_key(settings_file)
    assert loaded == "migrated-key-123"
    saved_json = json.loads(settings_file.read_text(encoding="utf-8"))
    assert saved_json == {"ui_language": "de"}

    key_file = tmp_path / "gemini_key"
    assert key_file.is_file()
    raw = key_file.read_bytes()
    if sys.platform == "win32":
        assert raw.startswith(b"dpapi-v1:")
        assert b"migrated-key-123" not in raw
    else:
        assert raw == b"migrated-key-123"
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600

    settings_file.write_text(json.dumps({"gemini_api_key": "stale-dup", "ui_language": "de"}), encoding="utf-8")
    assert secret_store.load_gemini_api_key(settings_file) == "migrated-key-123"
    assert "gemini_api_key" not in json.loads(settings_file.read_text(encoding="utf-8"))

    secret_store.save_gemini_api_key("", settings_file)
    assert not key_file.exists()
    assert secret_store.load_gemini_api_key(settings_file) == ""


def test_read_helpers_and_dpapi_fallback_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_file = tmp_path / "app_settings.json"
    settings_file.write_text("[1, 2, 3]", encoding="utf-8")
    assert secret_store._read_settings_dict(settings_file) == {}
    settings_file.write_text("{bad json", encoding="utf-8")
    assert secret_store._read_settings_dict(settings_file) == {}

    kf = tmp_path / "gemini_key"
    kf.write_text("dpapi-v1:abc", encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "linux")
    assert secret_store._read_key_file(settings_file) == ""

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(secret_store, "_apply_windows_owner_dacl", lambda _p: True)
    kf.write_text("dpapi-v1:!!!not-b64!!!", encoding="utf-8")
    assert secret_store._read_key_file(settings_file) == ""

    monkeypatch.setattr(secret_store, "dpapi_transform", lambda data, *, encrypt: data[::-1] if encrypt else data[::-1])
    secret_store.save_gemini_api_key("win-key", settings_file)
    assert kf.read_text(encoding="utf-8") == "dpapi-v1:" + base64.b64encode(b"yek-niw").decode("ascii")
    assert secret_store.load_gemini_api_key(settings_file) == "win-key"

    monkeypatch.setattr(secret_store, "dpapi_transform", lambda _data, *, encrypt: None)
    secret_store.save_gemini_api_key("fallback-key", settings_file)
    assert kf.read_text(encoding="utf-8") == "fallback-key"


def test_windows_owner_dacl_binds_and_applies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "acl.txt"
    target.write_bytes(b"data")
    sid_buf = ctypes.create_unicode_buffer("S-1-5-21-1000")
    sid_val = ctypes.c_void_p(ctypes.addressof(sid_buf))
    token_user_buf = ctypes.create_string_buffer(ctypes.sizeof(ctypes.c_void_p))
    ctypes.memmove(token_user_buf, ctypes.byref(sid_val), ctypes.sizeof(ctypes.c_void_p))
    calls: list[str] = []

    def _get_info(_tok: object, _cls: int, buf: ctypes.Array[ctypes.c_char] | None, size: int, needed: object) -> int:
        needed._obj.value = ctypes.sizeof(ctypes.c_void_p)
        if buf is not None and size >= ctypes.sizeof(ctypes.c_void_p):
            ctypes.memmove(buf, token_user_buf, ctypes.sizeof(ctypes.c_void_p))
        return 1

    def _sddl(sddl: str, _rev: int, out_sd: object, _sz: object) -> int:
        assert sddl == "D:P(A;;FA;;;S-1-5-21-1000)"
        out_sd._obj.value = 22
        return 1

    def _get_dacl(_sd: object, present: object, dacl: object, _def: object) -> int:
        present._obj.value = 1
        dacl._obj.value = 33
        return 1

    def _set_info(path_s: str, obj_t: int, flags: int, _o: object, _g: object, _d: object, _s: object) -> int:
        assert path_s == str(target) and obj_t == 1 and flags == 0x80000004
        calls.append("set")
        return 0

    k32 = _FakeCDLL(
        {
            "GetCurrentProcess": lambda: 1,
            "LocalFree": lambda _p: calls.append("free"),
            "CloseHandle": lambda _h: calls.append("close"),
        }
    )
    adv_syms: dict[str, object] = {
        "OpenProcessToken": lambda _p, _a, out_tok: (setattr(out_tok._obj, "value", 11) or 1),
        "GetTokenInformation": _get_info,
        "ConvertSidToStringSidW": lambda _s, out_str: (setattr(out_str._obj, "value", ctypes.addressof(sid_buf)) or 1),
        "ConvertStringSecurityDescriptorToSecurityDescriptorW": _sddl,
        "GetSecurityDescriptorDacl": _get_dacl,
        "SetNamedSecurityInfoW": _set_info,
    }
    adv = _FakeCDLL(adv_syms)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(secret_store, "load_windll", lambda: SimpleNamespace(kernel32=k32, advapi32=adv))
    assert secret_store._apply_windows_owner_dacl(target) is True
    assert "set" in calls and calls.count("free") == 2 and "close" in calls

    adv._symbols["SetNamedSecurityInfoW"] = _FakeFunc(lambda *_a: 5)
    assert secret_store._apply_windows_owner_dacl(target) is False
    adv._symbols["GetSecurityDescriptorDacl"] = _FakeFunc(lambda *_a: 0)
    assert secret_store._apply_windows_owner_dacl(target) is False
    adv._symbols["ConvertStringSecurityDescriptorToSecurityDescriptorW"] = _FakeFunc(lambda *_a: 0)
    assert secret_store._apply_windows_owner_dacl(target) is False
    adv._symbols["OpenProcessToken"] = _FakeFunc(lambda *_a: 0)
    assert secret_store._apply_windows_owner_dacl(target) is False
    monkeypatch.setattr(secret_store, "load_windll", lambda: SimpleNamespace(kernel32=object(), advapi32=object()))
    assert secret_store._apply_windows_owner_dacl(target) is False


def test_os_backend_dispatch_respects_default_settings_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_file = tmp_path / "app_settings.json"
    monkeypatch.setattr(secret_store, "_DEFAULT_SETTINGS_FILE", settings_file)
    monkeypatch.setattr(secret_store, "macos_keychain_read", lambda: "mac-k")
    monkeypatch.setattr(secret_store, "macos_keychain_write", lambda _s: True)
    monkeypatch.setattr(secret_store, "macos_keychain_delete", lambda: None)
    monkeypatch.setattr(secret_store, "libsecret_read", lambda: "lin-k")
    monkeypatch.setattr(secret_store, "libsecret_write", lambda _s: True)
    monkeypatch.setattr(secret_store, "libsecret_delete", lambda: None)

    monkeypatch.setattr(sys, "platform", "darwin")
    assert secret_store.load_gemini_api_key(settings_file) == "mac-k"
    secret_store.save_gemini_api_key("m", settings_file)
    secret_store.save_gemini_api_key("", settings_file)

    monkeypatch.setattr(sys, "platform", "linux")
    assert secret_store.load_gemini_api_key(settings_file) == "lin-k"
    secret_store.save_gemini_api_key("l", settings_file)
    secret_store.save_gemini_api_key(None, settings_file)

    other_file = tmp_path / "other" / "app_settings.json"
    assert secret_store._read_os_backend(other_file) == ""
    assert secret_store._write_os_backend(other_file, "x") is False
    secret_store._delete_os_backend(other_file)
    assert _os_keyrings.dpapi_transform(b"", encrypt=True) is None
