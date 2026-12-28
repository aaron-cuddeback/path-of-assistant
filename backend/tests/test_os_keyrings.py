"""Unit tests for backend/app/security/_os_keyrings.py."""

from __future__ import annotations

import ctypes
import ctypes.util
from types import SimpleNamespace

import pytest

from app.security import _os_keyrings


class _FakeFunc:
    def __init__(self, impl: object) -> None:
        self._impl = impl
        self.argtypes: list[object] = []
        self.restype: object = None

    def __call__(self, *args: object) -> object:
        if callable(self._impl):
            return self._impl(*args)
        raise TypeError("fake symbol is not callable")


class _FakeCDLL(ctypes.CDLL):
    def __init__(self, symbols: dict[str, object]) -> None:
        self._symbols = {k: _FakeFunc(v) if callable(v) else v for k, v in symbols.items()}

    def __getitem__(self, name_or_ordinal: str | int) -> _FakeFunc:
        val = self._symbols[str(name_or_ordinal)]
        assert isinstance(val, _FakeFunc)
        return val

    def __getattr__(self, name: str) -> object:
        return self._symbols[name]


def test_bind_helpers_and_dpapi_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    kept: list[ctypes.Array[ctypes.c_char]] = []
    freed: list[int] = []

    def _transform(in_p: object, out_p: object) -> int:
        in_blob = in_p._obj
        src = ctypes.string_at(int(in_blob.pbData), int(in_blob.cbData))
        transformed = src[::-1]
        buf = ctypes.create_string_buffer(transformed, len(transformed))
        kept.append(buf)
        out_blob = out_p._obj
        out_blob.cbData = len(transformed)
        out_blob.pbData = ctypes.addressof(buf)
        return 1

    k32 = _FakeCDLL({"LocalFree": lambda ptr: freed.append(int(ptr))})
    crypt = _FakeCDLL(
        {
            "CryptProtectData": lambda ip, _d, _e, _r, _p, _f, op: _transform(ip, op),
            "CryptUnprotectData": lambda ip, _d, _e, _r, _p, _f, op: _transform(ip, op),
        }
    )
    monkeypatch.setattr(_os_keyrings, "load_windll", lambda: SimpleNamespace(kernel32=k32, crypt32=crypt))
    enc = _os_keyrings.dpapi_transform(b"secret-123", encrypt=True)
    assert enc == b"321-terces"
    assert _os_keyrings.dpapi_transform(enc, encrypt=False) == b"secret-123"
    assert _os_keyrings.dpapi_transform(b"", encrypt=True) is None
    assert len(freed) == 2

    crypt_fail = _FakeCDLL({"CryptProtectData": lambda *_a: 0, "CryptUnprotectData": lambda *_a: 0})
    monkeypatch.setattr(_os_keyrings, "load_windll", lambda: SimpleNamespace(kernel32=k32, crypt32=crypt_fail))
    assert _os_keyrings.dpapi_transform(b"x", encrypt=True) is None

    monkeypatch.setattr(_os_keyrings, "load_windll", lambda: SimpleNamespace(kernel32=object(), crypt32=object()))
    assert _os_keyrings.dpapi_transform(b"x", encrypt=True) is None
    assert _os_keyrings._load_cdll("nonexistent_poa_lib_xyz.so") is None


def test_macos_keychain_bind_read_write_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, bytes] = {}
    pw_bufs: list[ctypes.Array[ctypes.c_char]] = []
    released: list[int] = []

    def _find(_kc: object, _sl: int, _s: bytes, _al: int, _a: bytes, plen: object, pdata: object, item: object) -> int:
        if "k" not in store:
            return -25300
        if plen is not None and pdata is not None:
            buf = ctypes.create_string_buffer(store["k"], len(store["k"]))
            pw_bufs.append(buf)
            plen._obj.value = len(store["k"])
            pdata._obj.value = ctypes.addressof(buf)
        item._obj.value = 99
        return 0

    sec = _FakeCDLL(
        {
            "SecKeychainFindGenericPassword": _find,
            "SecKeychainItemFreeContent": lambda _a, _b: 0,
            "SecKeychainAddGenericPassword": lambda _kc, _sl, _s, _al, _a, n, raw, _o: (store.__setitem__("k", raw[:n]), 0)[1],
            "SecKeychainItemModifyAttributesAndData": lambda _i, _a, n, raw: (store.__setitem__("k", raw[:n]), 0)[1],
            "SecKeychainItemDelete": lambda _i: (store.pop("k", None), 0)[1],
        }
    )
    cf = _FakeCDLL({"CFRelease": lambda p: released.append(1)})
    libs = {_os_keyrings._MACOS_SECURITY_LIB: sec, _os_keyrings._MACOS_CF_LIB: cf}
    monkeypatch.setattr(_os_keyrings, "_load_cdll", lambda name: libs.get(name))

    assert _os_keyrings.macos_keychain_read() == ""
    assert _os_keyrings.macos_keychain_write("mac-1") is True
    assert _os_keyrings.macos_keychain_read() == "mac-1"
    assert _os_keyrings.macos_keychain_write("mac-2") is True
    assert _os_keyrings.macos_keychain_read() == "mac-2"
    _os_keyrings.macos_keychain_delete()
    assert _os_keyrings.macos_keychain_read() == ""
    assert len(released) == 4

    monkeypatch.setattr(_os_keyrings, "_load_cdll", lambda _name: None)
    assert _os_keyrings.macos_keychain_read() == ""
    assert _os_keyrings.macos_keychain_write("x") is False
    _os_keyrings.macos_keychain_delete()


def test_libsecret_bind_paths_errors_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, bytes] = {}
    held: list[ctypes.Array[ctypes.c_char]] = []
    events: list[str] = []
    state = {"schema": 88, "table": 77, "set_err": False, "raise_lookup": False}

    def _lookup(_sc: object, _at: object, _ca: object, err: object) -> int:
        if state["raise_lookup"]:
            raise RuntimeError("boom")
        if state["set_err"]:
            err._obj.value = 55
        if "k" not in store:
            return 0
        buf = ctypes.create_string_buffer(store["k"])
        held.append(buf)
        return ctypes.addressof(buf)

    def _store(_sc: object, _at: object, col: bytes, _lbl: bytes, pw: bytes, _ca: object, _err: object) -> int:
        assert col == b"default"
        store["k"] = pw
        return 1

    fake_lib = _FakeCDLL(
        {
            "g_str_hash": 1,
            "g_str_equal": 2,
            "g_hash_table_new": lambda _h, _e: state["table"],
            "g_hash_table_insert": lambda _t, _k, _v: None,
            "g_hash_table_unref": lambda _t: events.append("unref"),
            "secret_get_schema": lambda _t: state["schema"],
            "secret_password_lookupv_sync": _lookup,
            "secret_password_storev_sync": _store,
            "secret_password_clearv_sync": lambda _sc, _at, _ca, _err: (store.pop("k", None), 1)[1],
            "secret_password_free": lambda _p: events.append("free"),
            "g_error_free": lambda _p: events.append("gerr"),
        }
    )
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/fake-dbus")
    monkeypatch.setattr(ctypes.util, "find_library", lambda _name: "libsecret-1.so.0")
    monkeypatch.setattr(_os_keyrings, "_load_cdll", lambda _name: fake_lib)

    assert _os_keyrings.libsecret_write("lin-1") is True
    assert _os_keyrings.libsecret_read() == "lin-1"
    state["set_err"] = True
    assert _os_keyrings.libsecret_read() == ""
    assert "gerr" in events and "free" in events and "unref" in events
    state["set_err"] = False
    _os_keyrings.libsecret_delete()
    assert _os_keyrings.libsecret_read() == ""

    events.clear()
    state["raise_lookup"] = True
    with pytest.raises(RuntimeError, match="boom"):
        _os_keyrings.libsecret_read()
    assert events == ["unref"]

    state["raise_lookup"] = False
    state["schema"] = 0
    assert _os_keyrings.libsecret_read() == ""
    state["table"] = 0
    assert _os_keyrings.libsecret_write("x") is False
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    assert _os_keyrings.libsecret_read() == ""
    _os_keyrings.libsecret_delete()
