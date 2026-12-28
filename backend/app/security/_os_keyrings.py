"""OS-native DPAPI, macOS Keychain, and Linux libsecret ctypes adapters (zero external packages)."""

from __future__ import annotations

import ctypes
import ctypes.util
import os

_SERVICE_BYTES = b"path-of-assistant"
_ACCOUNT_BYTES = b"gemini_api_key"
_LABEL_BYTES = b"Path of Assistant Gemini API key"
_LIBSECRET_DEFAULT_COLLECTION = b"default"
_MACOS_SECURITY_LIB = "/System/Library/Frameworks/Security.framework/Security"
_MACOS_CF_LIB = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_SECRET_SCHEMA_COMPAT_NETWORK = 1


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.c_void_p),
    ]


def load_windll() -> object | None:
    return getattr(ctypes, "windll", None)


def _load_cdll(name: str) -> ctypes.CDLL | None:
    try:
        return ctypes.CDLL(name)
    except OSError:
        return None


def _bind_dpapi_apis(windll: object) -> tuple[ctypes.CDLL, ctypes.CDLL] | None:
    k32: object = getattr(windll, "kernel32", None)
    crypt: object = getattr(windll, "crypt32", None)
    if not isinstance(k32, ctypes.CDLL) or not isinstance(crypt, ctypes.CDLL):
        return None
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p
    crypt.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt.CryptProtectData.restype = ctypes.c_int
    crypt.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt.CryptUnprotectData.restype = ctypes.c_int
    return k32, crypt


def _call_dpapi(crypt: ctypes.CDLL, blob_in: _DataBlob, blob_out: _DataBlob, encrypt: bool) -> int:
    if encrypt:
        return int(
            crypt.CryptProtectData(
                ctypes.byref(blob_in), "PathOfAssistant", None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
            )
        )
    return int(
        crypt.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
        )
    )


def dpapi_transform(data: bytes, *, encrypt: bool) -> bytes | None:
    """Encrypt or decrypt bytes via Windows DPAPI for the current user account."""
    windll = load_windll()
    apis = _bind_dpapi_apis(windll) if windll is not None else None
    if apis is None or not data:
        return None
    k32, crypt = apis
    in_buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _DataBlob(len(data), ctypes.addressof(in_buf))
    blob_out = _DataBlob()
    ok = _call_dpapi(crypt, blob_in, blob_out, encrypt)
    try:
        if not ok or not blob_out.pbData:
            return None
        return ctypes.string_at(int(blob_out.pbData), int(blob_out.cbData))
    finally:
        if blob_out.pbData:
            k32.LocalFree(blob_out.pbData)


def _bind_macos_keychain_apis() -> tuple[ctypes.CDLL, ctypes.CDLL] | None:
    sec = _load_cdll(_MACOS_SECURITY_LIB)
    cf = _load_cdll(_MACOS_CF_LIB)
    if sec is None or cf is None:
        return None
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    sec.SecKeychainFindGenericPassword.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    sec.SecKeychainFindGenericPassword.restype = ctypes.c_int32
    sec.SecKeychainItemFreeContent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    sec.SecKeychainItemFreeContent.restype = ctypes.c_int32
    sec.SecKeychainItemModifyAttributesAndData.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p,
    ]
    sec.SecKeychainItemModifyAttributesAndData.restype = ctypes.c_int32
    sec.SecKeychainAddGenericPassword.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_void_p,
    ]
    sec.SecKeychainAddGenericPassword.restype = ctypes.c_int32
    sec.SecKeychainItemDelete.argtypes = [ctypes.c_void_p]
    sec.SecKeychainItemDelete.restype = ctypes.c_int32
    return sec, cf


def _macos_find_item(sec: ctypes.CDLL) -> tuple[int, ctypes.c_void_p]:
    item = ctypes.c_void_p()
    status = int(
        sec.SecKeychainFindGenericPassword(
            None, len(_SERVICE_BYTES), _SERVICE_BYTES, len(_ACCOUNT_BYTES), _ACCOUNT_BYTES,
            None, None, ctypes.byref(item),
        )
    )
    return status, item


def _decode_macos_secret(pw_data: ctypes.c_void_p, pw_len: ctypes.c_uint32) -> str:
    if not pw_data.value:
        return ""
    return ctypes.string_at(int(pw_data.value), int(pw_len.value)).decode("utf-8", errors="ignore").strip()


def macos_keychain_read() -> str:
    apis = _bind_macos_keychain_apis()
    if apis is None:
        return ""
    sec, cf = apis
    pw_len = ctypes.c_uint32(0)
    pw_data = ctypes.c_void_p()
    item = ctypes.c_void_p()
    status = int(
        sec.SecKeychainFindGenericPassword(
            None, len(_SERVICE_BYTES), _SERVICE_BYTES, len(_ACCOUNT_BYTES), _ACCOUNT_BYTES,
            ctypes.byref(pw_len), ctypes.byref(pw_data), ctypes.byref(item),
        )
    )
    try:
        return _decode_macos_secret(pw_data, pw_len) if status == 0 else ""
    finally:
        if pw_data.value:
            sec.SecKeychainItemFreeContent(None, pw_data)
        if item.value:
            cf.CFRelease(item)


def macos_keychain_write(secret: str) -> bool:
    apis = _bind_macos_keychain_apis()
    if apis is None:
        return False
    sec, cf = apis
    raw = secret.encode("utf-8")
    status, item = _macos_find_item(sec)
    try:
        if status == 0 and item.value:
            return int(sec.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw)) == 0
        rc = sec.SecKeychainAddGenericPassword(
            None, len(_SERVICE_BYTES), _SERVICE_BYTES, len(_ACCOUNT_BYTES), _ACCOUNT_BYTES, len(raw), raw, None,
        )
        return int(rc) == 0
    finally:
        if item.value:
            cf.CFRelease(item)


def macos_keychain_delete() -> None:
    apis = _bind_macos_keychain_apis()
    if apis is None:
        return
    sec, cf = apis
    status, item = _macos_find_item(sec)
    try:
        if status == 0 and item.value:
            sec.SecKeychainItemDelete(item)
    finally:
        if item.value:
            cf.CFRelease(item)


def _bind_libsecret_api() -> ctypes.CDLL | None:
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").strip():
        return None
    lib_name = ctypes.util.find_library("secret-1")
    lib = _load_cdll(lib_name) if lib_name else None
    if lib is None:
        return None
    lib.secret_get_schema.argtypes = [ctypes.c_int]
    lib.secret_get_schema.restype = ctypes.c_void_p
    lib.g_hash_table_new.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.g_hash_table_new.restype = ctypes.c_void_p
    lib.g_hash_table_insert.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    lib.g_hash_table_insert.restype = None
    lib.g_hash_table_unref.argtypes = [ctypes.c_void_p]
    lib.g_hash_table_unref.restype = None
    lib.secret_password_lookupv_sync.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    lib.secret_password_lookupv_sync.restype = ctypes.c_void_p
    lib.secret_password_storev_sync.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    lib.secret_password_storev_sync.restype = ctypes.c_int
    lib.secret_password_clearv_sync.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    lib.secret_password_clearv_sync.restype = ctypes.c_int
    lib.secret_password_free.argtypes = [ctypes.c_void_p]
    lib.secret_password_free.restype = None
    lib.g_error_free.argtypes = [ctypes.c_void_p]
    lib.g_error_free.restype = None
    return lib


def _open_libsecret_ctx() -> tuple[ctypes.CDLL, int, int, tuple[ctypes.Array[ctypes.c_char], ...]] | None:
    lib = _bind_libsecret_api()
    if lib is None:
        return None
    attrs_raw: int | None = lib.g_hash_table_new(lib.g_str_hash, lib.g_str_equal)
    if not attrs_raw:
        return None
    schema: int | None = lib.secret_get_schema(_SECRET_SCHEMA_COMPAT_NETWORK)
    if not schema:
        lib.g_hash_table_unref(attrs_raw)
        return None
    k_server = ctypes.create_string_buffer(b"server")
    v_server = ctypes.create_string_buffer(_SERVICE_BYTES)
    k_user = ctypes.create_string_buffer(b"user")
    v_user = ctypes.create_string_buffer(_ACCOUNT_BYTES)
    lib.g_hash_table_insert(attrs_raw, ctypes.addressof(k_server), ctypes.addressof(v_server))
    lib.g_hash_table_insert(attrs_raw, ctypes.addressof(k_user), ctypes.addressof(v_user))
    return lib, int(schema), int(attrs_raw), (k_server, v_server, k_user, v_user)


def _cleanup_libsecret(lib: ctypes.CDLL, attrs: int, err: ctypes.c_void_p) -> None:
    if err.value:
        lib.g_error_free(err)
    lib.g_hash_table_unref(attrs)


def libsecret_read() -> str:
    ctx = _open_libsecret_ctx()
    if ctx is None:
        return ""
    lib, schema, attrs, _keep = ctx
    err = ctypes.c_void_p()
    ptr = lib.secret_password_lookupv_sync(schema, attrs, None, ctypes.byref(err))
    try:
        valid = bool(ptr) and not err.value
        return ctypes.string_at(int(ptr)).decode("utf-8", errors="ignore").strip() if valid else ""
    finally:
        if ptr:
            lib.secret_password_free(ptr)
        _cleanup_libsecret(lib, attrs, err)


def libsecret_write(secret: str) -> bool:
    ctx = _open_libsecret_ctx()
    if ctx is None:
        return False
    lib, schema, attrs, _keep = ctx
    err = ctypes.c_void_p()
    ok = int(
        lib.secret_password_storev_sync(
            schema, attrs, _LIBSECRET_DEFAULT_COLLECTION, _LABEL_BYTES, secret.encode("utf-8"), None, ctypes.byref(err),
        )
    )
    try:
        return bool(ok) and not err.value
    finally:
        _cleanup_libsecret(lib, attrs, err)


def libsecret_delete() -> None:
    ctx = _open_libsecret_ctx()
    if ctx is None:
        return
    lib, schema, attrs, _keep = ctx
    err = ctypes.c_void_p()
    try:
        lib.secret_password_clearv_sync(schema, attrs, None, ctypes.byref(err))
    finally:
        _cleanup_libsecret(lib, attrs, err)
