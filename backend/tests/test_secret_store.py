"""Unit tests for backend/app/security/secret_store.py and _os_keyrings.py."""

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

from app.security import _os_keyrings, secret_store


def test_write_owner_only_bytes_perms_and_error_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "nested" / "secret.txt"
    secret_store.write_owner_only_bytes(target, b"hello-secret")
    assert target.read_bytes() == b"hello-secret"
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    failing = tmp_path / "fail.txt"
    tmp_path_expected = failing.with_name(f".{failing.name}.{os.getpid()}.tmp")

    def _boom(_fd: int, _data: object) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(os, "write", _boom)
    with pytest.raises(OSError, match="disk full"):
        secret_store.write_owner_only_bytes(failing, b"abc")
    assert not failing.exists()
    assert not tmp_path_expected.exists()


def test_write_owner_only_bytes_handles_chmod_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "chmod_skip.txt"

    def _chmod_boom(_p: str, _m: int) -> None:
        raise OSError("unsupported")

    monkeypatch.setattr(os, "chmod", _chmod_boom)
    secret_store.write_owner_only_bytes(target, b"ok")
    assert target.read_bytes() == b"ok"


def test_load_save_and_clear_migrates_legacy_plaintext_key(tmp_path: Path) -> None:
    settings_file = tmp_path / "app_settings.json"
    settings_file.write_text(
        json.dumps({"gemini_api_key": "  migrated-key-123  ", "ui_language": "de"}),
        encoding="utf-8",
    )
    loaded = secret_store.load_gemini_api_key(settings_file)
    assert loaded == "migrated-key-123"
    saved_json = json.loads(settings_file.read_text(encoding="utf-8"))
    assert "gemini_api_key" not in saved_json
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

    assert secret_store.load_gemini_api_key(settings_file) == "migrated-key-123"
    settings_file.write_text(json.dumps({"gemini_api_key": "stale-dup", "ui_language": "de"}), encoding="utf-8")
    assert secret_store.load_gemini_api_key(settings_file) == "migrated-key-123"
    assert "gemini_api_key" not in json.loads(settings_file.read_text(encoding="utf-8"))

    secret_store.save_gemini_api_key("", settings_file)
    assert not key_file.exists()
    assert secret_store.load_gemini_api_key(settings_file) == ""


def test_read_helpers_handle_invalid_settings_and_key_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    kf.write_text("dpapi-v1:!!!not-b64!!!", encoding="utf-8")
    assert secret_store._read_key_file(settings_file) == ""


def test_mocked_dpapi_round_trip_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(secret_store, "_apply_windows_owner_dacl", lambda _p: True)

    kept_bufs: list[ctypes.Array[ctypes.c_char]] = []

    def _transform(in_p: object, out_p: object) -> int:
        in_blob = in_p._obj
        src = ctypes.string_at(int(in_blob.pbData), int(in_blob.cbData))
        transformed = src[::-1]
        buf = ctypes.create_string_buffer(transformed, len(transformed))
        kept_bufs.append(buf)
        out_blob = out_p._obj
        out_blob.cbData = len(transformed)
        out_blob.pbData = ctypes.addressof(buf)
        return 1

    def _protect(in_p: object, _d: object, _e: object, _r: object, _pr: object, _f: int, out_p: object) -> int:
        return _transform(in_p, out_p)

    def _unprotect(in_p: object, _d: object, _e: object, _r: object, _pr: object, _f: int, out_p: object) -> int:
        return _transform(in_p, out_p)

    freed: list[int] = []
    fake_k32 = SimpleNamespace(LocalFree=lambda ptr: freed.append(int(ptr)))
    fake_crypt = SimpleNamespace(CryptProtectData=_protect, CryptUnprotectData=_unprotect)
    monkeypatch.setattr(_os_keyrings, "_bind_dpapi_apis", lambda _w: (fake_k32, fake_crypt))
    monkeypatch.setattr(_os_keyrings, "load_windll", object)

    settings_file = tmp_path / "app_settings.json"
    secret_store.save_gemini_api_key("win-key-xyz", settings_file)
    kf = tmp_path / "gemini_key"
    raw = kf.read_text(encoding="utf-8")
    assert raw.startswith("dpapi-v1:")
    assert base64.b64decode(raw.removeprefix("dpapi-v1:")) == b"zyx-yek-niw"
    assert secret_store.load_gemini_api_key(settings_file) == "win-key-xyz"
    assert len(freed) == 2

    fail_crypt = SimpleNamespace(CryptProtectData=lambda *_a: 0, CryptUnprotectData=lambda *_a: 0)
    monkeypatch.setattr(_os_keyrings, "_bind_dpapi_apis", lambda _w: (fake_k32, fail_crypt))
    assert _os_keyrings.dpapi_transform(b"abc", encrypt=True) is None

    monkeypatch.setattr(_os_keyrings, "_bind_dpapi_apis", lambda _w: None)
    assert _os_keyrings.dpapi_transform(b"abc", encrypt=True) is None
    secret_store.save_gemini_api_key("fallback-key", settings_file)
    assert kf.read_text(encoding="utf-8") == "fallback-key"


def test_mocked_windows_owner_dacl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "acl.txt"
    target.write_bytes(b"data")
    sid_buf = ctypes.create_unicode_buffer("S-1-5-21-1000")
    sid_val = ctypes.c_void_p(ctypes.addressof(sid_buf))
    token_user_buf = ctypes.create_string_buffer(ctypes.sizeof(ctypes.c_void_p))
    ctypes.memmove(token_user_buf, ctypes.byref(sid_val), ctypes.sizeof(ctypes.c_void_p))
    calls: list[str] = []

    def _open_token(_proc: object, _access: int, out_tok: object) -> int:
        out_tok._obj.value = 11
        return 1

    def _get_info(_tok: object, _cls: int, buf: ctypes.Array[ctypes.c_char] | None, size: int, needed: object) -> int:
        needed._obj.value = ctypes.sizeof(ctypes.c_void_p)
        if buf is not None and size >= ctypes.sizeof(ctypes.c_void_p):
            ctypes.memmove(buf, token_user_buf, ctypes.sizeof(ctypes.c_void_p))
        return 1

    def _sid_to_str(_sid: object, out_str: object) -> int:
        out_str._obj.value = ctypes.addressof(sid_buf)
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

    fake_k32 = SimpleNamespace(
        GetCurrentProcess=lambda: 1,
        LocalFree=lambda _p: calls.append("free"),
        CloseHandle=lambda _h: calls.append("close"),
    )
    fake_adv = SimpleNamespace(
        OpenProcessToken=_open_token,
        GetTokenInformation=_get_info,
        ConvertSidToStringSidW=_sid_to_str,
        ConvertStringSecurityDescriptorToSecurityDescriptorW=_sddl,
        GetSecurityDescriptorDacl=_get_dacl,
        SetNamedSecurityInfoW=_set_info,
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(secret_store, "load_windll", object)
    monkeypatch.setattr(secret_store, "_bind_win_acl_apis", lambda _w: (fake_k32, fake_adv))
    assert secret_store._apply_windows_owner_dacl(target) is True
    assert "set" in calls and calls.count("free") == 2 and "close" in calls

    fake_adv.SetNamedSecurityInfoW = lambda *_a: 5
    assert secret_store._apply_windows_owner_dacl(target) is False
    fake_adv.ConvertStringSecurityDescriptorToSecurityDescriptorW = lambda *_a: 0
    assert secret_store._apply_windows_owner_dacl(target) is False
    fake_adv.OpenProcessToken = lambda *_a: 0
    assert secret_store._apply_windows_owner_dacl(target) is False
    monkeypatch.setattr(secret_store, "_bind_win_acl_apis", lambda _w: None)
    assert secret_store._apply_windows_owner_dacl(target) is False


def test_mocked_macos_keychain_and_linux_libsecret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_file = tmp_path / "app_settings.json"
    monkeypatch.setattr(secret_store, "_DEFAULT_SETTINGS_FILE", settings_file)

    store: dict[str, bytes] = {}
    pw_buf_holder: list[ctypes.Array[ctypes.c_char]] = []

    def _find(_kc: object, _sl: int, _s: bytes, _al: int, _a: bytes, plen: object, pdata: object, item: object) -> int:
        if "gemini" not in store:
            return -25300
        if plen is not None and pdata is not None:
            buf = ctypes.create_string_buffer(store["gemini"], len(store["gemini"]))
            pw_buf_holder.append(buf)
            plen._obj.value = len(store["gemini"])
            pdata._obj.value = ctypes.addressof(buf)
        item._obj.value = 99
        return 0

    def _add(_kc: object, _sl: int, _s: bytes, _al: int, _a: bytes, length: int, raw: bytes, _o: object) -> int:
        store["gemini"] = raw[:length]
        return 0

    def _modify(_item: object, _attrs: object, length: int, raw: bytes) -> int:
        store["gemini"] = raw[:length]
        return 0

    def _delete(_item: object) -> int:
        store.pop("gemini", None)
        return 0

    sec = SimpleNamespace(
        SecKeychainFindGenericPassword=_find,
        SecKeychainItemFreeContent=lambda _a, _b: 0,
        SecKeychainAddGenericPassword=_add,
        SecKeychainItemModifyAttributesAndData=_modify,
        SecKeychainItemDelete=_delete,
    )
    cf = SimpleNamespace(CFRelease=lambda _p: None)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(_os_keyrings, "_bind_macos_keychain_apis", lambda: (sec, cf))

    secret_store.save_gemini_api_key("mac-1", settings_file)
    assert secret_store.load_gemini_api_key(settings_file) == "mac-1"
    secret_store.save_gemini_api_key("mac-2", settings_file)
    assert secret_store.load_gemini_api_key(settings_file) == "mac-2"
    secret_store.save_gemini_api_key(None, settings_file)
    assert secret_store.load_gemini_api_key(settings_file) == ""

    monkeypatch.setattr(_os_keyrings, "_bind_macos_keychain_apis", lambda: None)
    secret_store.save_gemini_api_key("mac-fallback", settings_file)
    assert (tmp_path / "gemini_key").read_text(encoding="utf-8") == "mac-fallback"

    ls_store: dict[str, bytes] = {}
    ls_holder: list[ctypes.Array[ctypes.c_char]] = []
    ls_events: list[str] = []

    def _lookup(_sc: object, _at: object, _ca: object, _err: object) -> int:
        if "gemini" not in ls_store:
            return 0
        buf = ctypes.create_string_buffer(ls_store["gemini"])
        ls_holder.append(buf)
        return ctypes.addressof(buf)

    def _store(_sc: object, _at: object, col: bytes, _lbl: bytes, pw: bytes, _ca: object, _err: object) -> int:
        assert col == b"default"
        ls_store["gemini"] = pw
        return 1

    def _clear(_sc: object, _at: object, _ca: object, _err: object) -> int:
        ls_store.pop("gemini", None)
        return 1

    fake_lib = SimpleNamespace(
        g_str_hash=1,
        g_str_equal=2,
        g_hash_table_new=lambda _h, _e: 77,
        g_hash_table_insert=lambda _t, _k, _v: None,
        g_hash_table_unref=lambda _t: ls_events.append("unref"),
        secret_get_schema=lambda _t: 88,
        secret_password_lookupv_sync=_lookup,
        secret_password_storev_sync=_store,
        secret_password_clearv_sync=_clear,
        secret_password_free=lambda _p: ls_events.append("free"),
        g_error_free=lambda _p: ls_events.append("gerr"),
    )
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(_os_keyrings, "_bind_libsecret_api", lambda: fake_lib)

    secret_store.save_gemini_api_key("lin-1", settings_file)
    assert not (tmp_path / "gemini_key").exists()
    assert secret_store.load_gemini_api_key(settings_file) == "lin-1"
    assert "free" in ls_events and "unref" in ls_events
    secret_store.save_gemini_api_key("", settings_file)
    assert secret_store.load_gemini_api_key(settings_file) == ""

    fake_lib.secret_get_schema = lambda _t: 0
    assert _os_keyrings.libsecret_read() == ""
    monkeypatch.setattr(_os_keyrings, "_bind_libsecret_api", lambda: None)
    assert _os_keyrings.libsecret_write("x") is False
    _os_keyrings.libsecret_delete()

    monkeypatch.undo()
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secret_store, "_DEFAULT_SETTINGS_FILE", settings_file)
    assert _os_keyrings._bind_libsecret_api() is None
