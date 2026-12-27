from __future__ import annotations

import ctypes
import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

oa = importlib.import_module("overlay_app")
oh = importlib.import_module("app._overlay_helpers")

WORK = (0, 0, 1920, 1040)


class _FakeWindow:
    def __init__(self, fail: Exception | None = None) -> None:
        self.events: list[tuple[object, ...]] = []
        self.fail = fail

    def _maybe_fail(self) -> None:
        if self.fail is not None:
            raise self.fail

    def show(self) -> None:
        self._maybe_fail()
        self.events.append(("show",))

    def hide(self) -> None:
        self._maybe_fail()
        self.events.append(("hide",))

    def resize(self, width: int, height: int) -> None:
        self._maybe_fail()
        self.events.append(("resize", width, height))

    def move(self, x: int, y: int) -> None:
        self._maybe_fail()
        self.events.append(("move", x, y))

    def destroy(self) -> None:
        self._maybe_fail()
        self.events.append(("destroy",))

    def evaluate_js(self, script: str) -> None:
        self._maybe_fail()
        self.events.append(("js", script))


class _FakeFn:
    def __init__(self, impl) -> None:
        self._impl = impl
        self.argtypes: list[object] = []
        self.restype: object = None

    def __call__(self, *args: object) -> object:
        return self._impl(*args)


class _FakeRect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _FakePoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _FakeMsg(ctypes.Structure):
    _fields_ = [("wParam", ctypes.c_ulonglong)]


class _FakeMonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", _FakeRect),
        ("rcWork", _FakeRect),
        ("dwFlags", ctypes.c_ulong),
    ]


class _FakeWintypes:
    DWORD = ctypes.c_ulong
    LONG = ctypes.c_long
    UINT = ctypes.c_uint
    BOOL = ctypes.c_int
    BYTE = ctypes.c_ubyte
    COLORREF = ctypes.c_ulong
    HWND = ctypes.c_void_p
    HMONITOR = ctypes.c_void_p
    HANDLE = ctypes.c_void_p
    HGLOBAL = ctypes.c_void_p
    LPCWSTR = ctypes.c_wchar_p
    LPWSTR = ctypes.c_wchar_p
    RECT = _FakeRect
    POINT = _FakePoint
    MSG = _FakeMsg


def _default_win32_state(overrides: dict[str, object]) -> dict[str, object]:
    state: dict[str, object] = {
        "hwnd": 101,
        "is_window": 1,
        "is_iconic": 0,
        "is_visible": 1,
        "ex_style": 0,
        "set_pos_ok": 1,
        "dpi": 144,
        "rect": (100, 50, 440, 88),
        "work": (0, 0, 1920, 1040),
        "sys_params_ok": 1,
        "hmon": 55,
        "mon_info_ok": 1,
        "fg_hwnd": 202,
        "fg_title": "Path of Exile 2",
        "fg_pid": 999,
        "fg_exe": "/Games/PathOfExileSteam.exe",
        "open_proc": 77,
        "query_ok": 1,
        "clip_avail": 1,
        "clip_open": 1,
        "clip_data": 33,
        "clip_lock": 44,
        "clip_seq": 7,
        "reg_ok": 1,
        "peek_ok": 0,
        "msg_wparam": oa.HOTKEY_TOGGLE_DRAWER,
    }
    state.update(overrides)
    return state


def _recorder(calls: list[tuple[str, tuple[object, ...]]]):
    def _rec(name: str, fn):
        def _wrapped(*args: object):
            calls.append((name, args))
            return fn(*args)

        return _FakeFn(_wrapped)

    return _rec


def _build_fake_user32(state: dict[str, object], rec) -> SimpleNamespace:
    def _get_rect(_hwnd, byref_rect):
        byref_rect._obj.left, byref_rect._obj.top, byref_rect._obj.right, byref_rect._obj.bottom = state["rect"]
        return 1

    def _sys_params(_a, _b, byref_rect, _d):
        if not state["sys_params_ok"]:
            return 0
        byref_rect._obj.left, byref_rect._obj.top, byref_rect._obj.right, byref_rect._obj.bottom = state["work"]
        return 1

    def _mon_info(_hmon, byref_info):
        if not state["mon_info_ok"]:
            return 0
        rc = byref_info._obj.rcWork
        rc.left, rc.top, rc.right, rc.bottom = state["work"]
        return 1

    def _get_text(_hwnd, buf, _n):
        buf.value = state["fg_title"]
        return len(state["fg_title"])

    def _get_pid(_hwnd, byref_pid):
        byref_pid._obj.value = state["fg_pid"]
        return 1

    def _peek(byref_msg, *_rest):
        if not state["peek_ok"]:
            return 0
        byref_msg._obj.wParam = state["msg_wparam"]
        state["peek_ok"] = 0
        return 1

    return _populate_user32(state, rec, (_get_rect, _sys_params, _mon_info, _get_text, _get_pid, _peek))


def _populate_user32(state: dict[str, object], rec, handlers: tuple[object, ...]) -> SimpleNamespace:
    get_rect, sys_params, mon_info, get_text, get_pid, peek = handlers
    return SimpleNamespace(
        FindWindowW=rec("FindWindowW", lambda _c, _t: state["hwnd"]),
        IsWindow=rec("IsWindow", lambda _h: state["is_window"]),
        IsWindowVisible=rec("IsWindowVisible", lambda _h: state["is_visible"]),
        IsIconic=rec("IsIconic", lambda _h: state["is_iconic"]),
        GetWindowLongW=rec("GetWindowLongW", lambda _h, _i: state["ex_style"]),
        GetWindowRect=rec("GetWindowRect", get_rect),
        MonitorFromPoint=rec("MonitorFromPoint", lambda _p, _f: state["hmon"]),
        GetMonitorInfoW=rec("GetMonitorInfoW", mon_info),
        SetWindowLongW=rec("SetWindowLongW", lambda _h, _i, v: v),
        SetWindowPos=rec("SetWindowPos", lambda *a: state["set_pos_ok"]),
        SetLayeredWindowAttributes=rec("SetLayeredWindowAttributes", lambda *a: 1),
        ShowWindow=rec("ShowWindow", lambda *a: 1),
        SetForegroundWindow=rec("SetForegroundWindow", lambda _h: 1),
        GetForegroundWindow=rec("GetForegroundWindow", lambda: state["fg_hwnd"]),
        GetWindowTextLengthW=rec("GetWindowTextLengthW", lambda _h: len(state["fg_title"])),
        GetWindowTextW=rec("GetWindowTextW", get_text),
        GetWindowThreadProcessId=rec("GetWindowThreadProcessId", get_pid),
        SystemParametersInfoW=rec("SystemParametersInfoW", sys_params),
        GetSystemMetrics=rec("GetSystemMetrics", lambda idx: 1280 if idx == 0 else 720),
        GetDpiForWindow=rec("GetDpiForWindow", lambda _h: state["dpi"]),
        RegisterHotKey=rec("RegisterHotKey", lambda *a: state["reg_ok"]),
        UnregisterHotKey=rec("UnregisterHotKey", lambda *a: 1),
        PeekMessageW=rec("PeekMessageW", peek),
        GetClipboardSequenceNumber=rec("GetClipboardSequenceNumber", lambda: state["clip_seq"]),
        IsClipboardFormatAvailable=rec("IsClipboardFormatAvailable", lambda _f: state["clip_avail"]),
        OpenClipboard=rec("OpenClipboard", lambda _h: state["clip_open"]),
        CloseClipboard=rec("CloseClipboard", lambda: 1),
        GetClipboardData=rec("GetClipboardData", lambda _f: state["clip_data"]),
    )


def _build_fake_kernel32(state: dict[str, object], rec) -> SimpleNamespace:
    def _query_exe(_h, _f, buf, _size):
        if not state["query_ok"]:
            return 0
        buf.value = state["fg_exe"]
        return 1

    return SimpleNamespace(
        OpenProcess=rec("OpenProcess", lambda *a: state["open_proc"]),
        QueryFullProcessImageNameW=rec("QueryFullProcessImageNameW", _query_exe),
        CloseHandle=rec("CloseHandle", lambda _h: 1),
        GlobalLock=rec("GlobalLock", lambda _h: state["clip_lock"]),
        GlobalUnlock=rec("GlobalUnlock", lambda _h: 1),
    )


def _install_fake_win32(monkeypatch: pytest.MonkeyPatch, **overrides):
    calls: list[tuple[str, tuple[object, ...]]] = []
    state = _default_win32_state(overrides)
    rec = _recorder(calls)
    user32 = _build_fake_user32(state, rec)
    kernel32 = _build_fake_kernel32(state, rec)
    monkeypatch.setattr(oa, "IS_WINDOWS", True)
    monkeypatch.setattr(oa, "wt", _FakeWintypes)
    monkeypatch.setattr(oa, "MONITORINFO", _FakeMonitorInfo)
    monkeypatch.setattr(oa, "_user32", user32)
    monkeypatch.setattr(oa, "_kernel32", kernel32)
    monkeypatch.setattr(oa, "HWND_TOPMOST", -1)
    monkeypatch.setattr(oa.ctypes, "get_last_error", lambda: 42, raising=False)
    monkeypatch.setattr(oa.ctypes, "wstring_at", lambda _ptr: "Item Class: Bows")
    return state, calls, user32, kernel32


def _make_controller(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> oa.OverlayController:
    monkeypatch.setattr(oa, "POSITIONS_PATH", tmp_path / "positions.json")
    monkeypatch.setattr(oa, "SETTINGS_PATH", tmp_path / "settings.json")
    return oa.OverlayController(port=8765)


# --- Original pure geometry / hotkey / clip tests ---

def test_anchor_on_left_half_keeps_left_edge():
    anchor = oa._anchor_from_rect((40, 120, 380, 158), WORK)
    assert anchor == (40, 120, "left")
    assert oa._origin_from_anchor(anchor, (450, 660)) == (40, 120)


def test_anchor_on_right_half_keeps_right_edge():
    anchor = oa._anchor_from_rect((1560, 10, 1900, 48), WORK)
    assert anchor == (1900, 10, "right")
    assert oa._origin_from_anchor(anchor, (450, 660)) == (1450, 10)
    assert oa._origin_from_anchor(anchor, (340, 38)) == (1560, 10)


def test_resolve_position_uses_default_without_saved_point():
    assert oa._resolve_position(None, (450, 660), WORK, (1458, 12)) == (1458, 12)


def test_resolve_position_clamps_inside_monitor_work_area():
    assert oa._resolve_position((1800, 900), (450, 660), WORK, (1458, 12)) == (1470, 380)
    assert oa._resolve_position((-1500, 50), (450, 660), (-1920, 0, 0, 1040), (1458, 12)) == (-1500, 50)


def test_resolve_position_falls_back_when_monitor_is_gone():
    assert oa._resolve_position((-1500, 50), (450, 660), None, (1458, 12)) == (1458, 12)


def test_anchor_round_trip(tmp_path: Path):
    path = tmp_path / "overlay_positions.json"
    assert oa._load_anchor(path) is None
    oa._save_anchor(path, (40, 120, "left"))
    assert oa._load_anchor(path) == (40, 120, "left")
    path.write_text('{"anchor": [1, 2, "top"]}', encoding="utf-8")
    assert oa._load_anchor(path) is None
    path.write_text("[]", encoding="utf-8")
    assert oa._load_anchor(path) is None
    path.write_text('{"mini": [1, 2], "panel": [3, 4]}', encoding="utf-8")
    assert oa._load_anchor(path) is None
    path.write_text("not json", encoding="utf-8")
    assert oa._load_anchor(path) is None
    assert oh.parse_anchor_payload({"anchor": [True, 2, "left"]}, frozenset({"left", "right"})) is None
    assert oh.parse_anchor_payload({"anchor": ["bad", 2, "left"]}, frozenset({"left", "right"})) is None


def test_hotkey_only_active_in_game_or_overlay():
    own = 4242
    assert oa._hotkey_allowed("Path of Exile 2", "PathOfExileSteam.exe", 10, own)
    assert oa._hotkey_allowed("Path of Exile 2", "PathOfExile_x64.exe", 10, own)
    assert oa._hotkey_allowed("Path of Assistant Overlay", "pythonw.exe", own, own)
    assert not oa._hotkey_allowed("Path of Exile 2 Wiki - Google Chrome", "chrome.exe", 10, own)
    assert not oa._hotkey_allowed("Path of Exile 2 - YouTube", "msedge.exe", 11, own)
    assert not oa._hotkey_allowed("Discord", "Discord.exe", 12, own)
    assert oa._hotkey_allowed("Path of Exile 2", "", 13, own)
    assert not oa._hotkey_allowed("Path of Exile 2 builds", "", 13, own)
    assert not oa._hotkey_allowed("", "", 0, own)


def test_same_item_copied_again_is_compared_again():
    assert not oa._is_new_clip("item", 10.5, "item", 10.0)
    assert oa._is_new_clip("item", 13.0, "item", 10.0)
    assert oa._is_new_clip("other", 10.1, "item", 10.0)


def test_validate_hotkey_accepts_plain_and_modified_keys():
    assert oa._validate_hotkey(0x75, 0, "F6") == (0x75, 0, "F6")
    assert oa._validate_hotkey(0x44, oa.MOD_ALT | oa.MOD_SHIFT, "Alt+Shift+D") == (0x44, 5, "Alt+Shift+D")


def test_validate_hotkey_rejects_unusable_keys():
    for vk, mods in ((0x1B, 0), (0x11, 0), (0x01, 0), (0x43, oa.MOD_CONTROL), (0x75, 0x0008), (0, 0), (300, 0)):
        with pytest.raises(ValueError):
            oa._validate_hotkey(vk, mods, "x")
    for bad_vk, bad_mods in ((True, 0), (None, 0), ("abc", 0)):
        with pytest.raises(ValueError):
            oa._validate_hotkey(bad_vk, bad_mods, "x")


def test_hotkey_round_trip_and_defaults(tmp_path: Path):
    path = tmp_path / "overlay_settings.json"
    assert oa._load_hotkey(path) == oa.DEFAULT_HOTKEY
    oa._save_hotkey(path, (0x75, 0, "F6"))
    assert oa._load_hotkey(path) == (0x75, 0, "F6")
    path.write_text('{"hotkey": {"vk": 27, "mods": 0}}', encoding="utf-8")
    assert oa._load_hotkey(path) == oa.DEFAULT_HOTKEY
    path.write_text('{"hotkey": "bad"}', encoding="utf-8")
    assert oa._load_hotkey(path) == oa.DEFAULT_HOTKEY
    path.write_text("[]", encoding="utf-8")
    assert oa._load_hotkey(path) == oa.DEFAULT_HOTKEY
    path.write_text("garbage", encoding="utf-8")
    assert oa._load_hotkey(path) == oa.DEFAULT_HOTKEY
    oa._save_hotkey(path, (0x76, 0, "F7"))
    assert oa._load_hotkey(path) == (0x76, 0, "F7")


def test_save_anchor_and_hotkey_handle_oserror(tmp_path: Path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    oa._save_anchor(blocker / "anchor.json", (1, 2, "left"))
    oa._save_hotkey(blocker / "hotkey.json", (0x75, 0, "F6"))
    assert blocker.read_text(encoding="utf-8") == "x"
    assert not (blocker / "anchor.json").exists()
    assert not (blocker / "hotkey.json").exists()


# --- Overlay helpers, token, HTTP, ports, backend lifecycle ---

def test_overlay_coercion_and_hotkey_helpers():
    assert oh.as_int(True) == 1
    assert oh.as_int("42") == 42
    assert oh.as_int("bad", 7) == 7
    assert oh.opt_float_pref({"opacity": 0.7}, "opacity") == 0.7
    assert oh.opt_float_pref({"opacity": True}, "opacity") is None
    assert oh.should_release_hotkey(None, (1, 0, "a"), want=True) is False
    assert oh.should_release_hotkey((1, 0, "a"), (1, 0, "a"), want=False) is True


def test_overlay_transition_url_and_geometry_helpers():
    assert oh.auto_hide_transition(is_poe_or_self=True, hidden_by_focus=True) == "show"
    assert oh.auto_hide_transition(is_poe_or_self=False, hidden_by_focus=False) == "hide"
    assert oh.auto_hide_transition(is_poe_or_self=True, hidden_by_focus=False) is None
    assert oh.build_overlay_url(8765, "tok").endswith("#token=tok")
    assert oh.build_overlay_url(8765, "") == "http://127.0.0.1:8765/overlay?native=1"
    assert oh.resolve_geometry_origin(None, (100, 50), (10, 20), lambda _x, _y: WORK) == (10, 20)
    assert oh.resolve_geometry_origin((1900, 10, "right"), (450, 660), (0, 0), lambda _x, _y: WORK) == (1450, 10)
    assert oh.resolve_geometry_origin((10, 10, "left"), (100, 50), (5, 6), lambda _x, _y: None) == (5, 6)


def test_read_server_token_and_auth_headers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    tok_file = tmp_path / "token"
    tok_file.write_text("abc123\n", encoding="utf-8")
    monkeypatch.setenv("POA_TOKEN_FILE", str(tok_file))
    assert oa._read_server_token() == "abc123"
    assert oh.auth_headers(oa._read_server_token(), {"A": "1"}) == {"A": "1", "X-POA-Token": "abc123"}
    monkeypatch.setenv("POA_SERVER_TOKEN", "envtok")
    assert oa._read_server_token() == "envtok"
    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    monkeypatch.setenv("POA_TOKEN_FILE", str(tmp_path / "missing"))
    assert oa._read_server_token() == ""


def test_http_get_and_post_json(monkeypatch: pytest.MonkeyPatch):
    class _FakeResp:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(oa, "_read_server_token", lambda: "tok")
    monkeypatch.setattr(oa.urllib.request, "urlopen", lambda req, timeout=2.0: _FakeResp(200, b'{"ok": true}'))
    assert oa._http_get_json("http://127.0.0.1:8765/state") == {"ok": True}
    assert oa._http_post_json("http://127.0.0.1:8765/cmd", {"x": 1}) == {"ok": True}

    monkeypatch.setattr(oa.urllib.request, "urlopen", lambda req, timeout=2.0: _FakeResp(404, b'{}'))
    assert oa._http_get_json("http://127.0.0.1:8765/state") is None

    def _boom(_req, timeout=2.0):
        raise OSError("down")

    monkeypatch.setattr(oa.urllib.request, "urlopen", _boom)
    assert oa._http_get_json("http://127.0.0.1:8765/state") is None
    assert oa._http_post_json("http://127.0.0.1:8765/cmd", {"x": 1}) is None
    assert oh.decode_json_dict(b"[1,2]") is None


def test_port_resolution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(oa, "BACKEND_DIR", tmp_path)
    (tmp_path / "data").mkdir()
    port_file = tmp_path / "data" / "server_port.txt"
    port_file.write_text("9001", encoding="utf-8")
    cands = oh.candidate_ports(port_file)
    assert cands[0] == 9001 and 8765 in cands

    assert oa._resolve_server_port(9999) == 9999
    monkeypatch.setenv("PORT", "9876")
    assert oa._resolve_server_port(None) == 9876
    monkeypatch.delenv("PORT", raising=False)

    monkeypatch.setattr(oa, "_http_get_json", lambda url, timeout=0.8: {"ok": True} if ":9001/" in url else None)
    assert oa._resolve_server_port(None) == 9001

    monkeypatch.setattr(oa, "_http_get_json", lambda url, timeout=0.8: None)
    free_port = oa._resolve_server_port(None)
    assert 8765 <= free_port <= 8775

    class _BusySock:
        def bind(self, _addr):
            raise OSError("busy")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(oh.socket, "socket", lambda *_a: _BusySock())
    assert oh.find_free_port() == 8765


def test_ensure_backend_running_modes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(oa, "BACKEND_DIR", tmp_path)
    monkeypatch.setattr(oa.time, "sleep", lambda _s: None)
    monkeypatch.setattr(oa, "_http_get_json", lambda url, timeout=1.5: {"ok": True})
    assert oa._ensure_backend_running(8765) is None

    class _Proc:
        def __init__(self, rc: int | None = None) -> None:
            self.returncode = rc

        def poll(self):
            return self.returncode

    seq = iter([None, {"ok": True}])
    monkeypatch.setattr(oa, "_http_get_json", lambda url, timeout=1.0: next(seq))
    monkeypatch.setattr(oa.subprocess, "Popen", lambda *a, **kw: _Proc(None))
    proc = oa._ensure_backend_running(8765)
    assert proc is not None
    assert (tmp_path / "data" / "server_port.txt").read_text(encoding="utf-8") == "8765"

    monkeypatch.setattr(oa, "_http_get_json", lambda url, timeout=1.0: None)
    monkeypatch.setattr(oa.subprocess, "Popen", lambda *a, **kw: _Proc(2))
    with pytest.raises(RuntimeError, match="exited early"):
        oa._ensure_backend_running(8765)

    monkeypatch.setattr(oa.subprocess, "Popen", lambda *a, **kw: _Proc(None))
    with pytest.raises(RuntimeError, match="Timed out"):
        oa._ensure_backend_running(8765)

    assert oh.resolve_python_exe(sys.executable, is_windows=False) == sys.executable


# --- Win32 query helpers (Linux fallback + fake Windows) ---

def test_win32_helpers_linux_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(oa, "IS_WINDOWS", False)
    assert oa._get_screen_work_area() == (0, 0, 1920, 1080)
    assert oa._monitor_work_area_at(10, 10) is None
    assert oa._find_window_hwnd("x") == 0
    assert oa._get_foreground_title() == ""
    assert oa._foreground_window_info() == ("", "", 0)
    assert oa._read_clipboard_text() == ""
    assert oa._get_clipboard_seq() == 0


def test_win32_helpers_with_fake_adapters(monkeypatch: pytest.MonkeyPatch):
    state, _calls, _u32, k32 = _install_fake_win32(monkeypatch)
    assert oa._get_screen_work_area() == (0, 0, 1920, 1040)
    state["sys_params_ok"] = 0
    assert oa._get_screen_work_area() == (0, 0, 1280, 720)

    assert oa._monitor_work_area_at(10, 10) == (0, 0, 1920, 1040)
    state["mon_info_ok"] = 0
    assert oa._monitor_work_area_at(10, 10) is None
    state["hmon"] = 0
    assert oa._monitor_work_area_at(10, 10) is None

    assert oa._find_window_hwnd(oa.OVERLAY_TITLE) == 101
    assert oa._get_foreground_title() == "Path of Exile 2"
    assert oa._foreground_window_info() == ("Path of Exile 2", "PathOfExileSteam.exe", 999)
    assert oa._foreground_is_game_or_overlay() is True
    state["query_ok"] = 0
    assert oh.query_process_exe(k32, _FakeWintypes, 999, oa.PROCESS_QUERY_LIMITED_INFORMATION) == ""
    assert oh.query_process_exe(k32, _FakeWintypes, 0, oa.PROCESS_QUERY_LIMITED_INFORMATION) == ""
    state["fg_hwnd"] = 0
    assert oa._get_foreground_title() == ""
    assert oa._foreground_window_info() == ("", "", 0)

    assert oa._read_clipboard_text() == "Item Class: Bows"
    state["clip_lock"] = 0
    assert oa._read_clipboard_text() == ""
    state["clip_data"] = 0
    assert oa._read_clipboard_text() == ""
    state["clip_avail"] = 0
    assert oa._read_clipboard_text() == ""
    state["clip_avail"] = 1
    state["clip_open"] = 0
    monkeypatch.setattr(oa.time, "sleep", lambda _s: None)
    assert oa._read_clipboard_text() == ""
    assert oa._get_clipboard_seq() == 7


# --- OverlayController & OverlayBridge ---

def test_controller_styles_geometry_and_drag_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    state, calls, _u32, _k32 = _install_fake_win32(monkeypatch)
    c = _make_controller(monkeypatch, tmp_path)
    win = _FakeWindow()
    c.attach_window(win)

    assert c._ensure_hwnd() == 101
    assert c._ensure_hwnd() == 101
    assert c._get_dpi_scale() == pytest.approx(1.5)
    c._mode = "mini"
    c._click_through = True
    c._apply_win32_styles(ensure_visible=True)
    assert any(name == "SetWindowPos" for name, _ in calls)
    state["set_pos_ok"] = 0
    c._click_through = False
    c._apply_win32_styles(ensure_visible=False)
    state["set_pos_ok"] = 1

    geom = c._anchor_geometry("drawer", physical=True)
    assert geom[2] > 450
    c._apply_win32_geometry("drawer", activate=True)
    assert any(name == "SetForegroundWindow" for name, _ in calls)
    assert c._last_applied is not None

    state["rect"] = (50, 40, 500, 700)
    c._remember_user_position()
    assert c._anchor == (50, 40, "left")
    assert oa._load_anchor(tmp_path / "positions.json") == (50, 40, "left")


def test_controller_modes_and_visibility(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(oa, "IS_WINDOWS", False)
    posted: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        oa, "_http_post_json", lambda url, payload, timeout=5.0: posted.append((url, dict(payload))) or {"ok": True}
    )
    c = _make_controller(monkeypatch, tmp_path)
    win = _FakeWindow()
    c.attach_window(win)
    c._click_through = True
    assert c.set_mode("invalid") == {"mode": "mini", "click_through": True}
    c._visible = False
    assert c.set_mode("drawer", activate=True) == {"mode": "drawer", "click_through": False}
    assert ("show",) in win.events
    assert c.set_opacity(0.1) == {"opacity": 0.35}
    assert c.set_click_through(True) == {"click_through": True, "mode": "mini"}
    assert c.set_auto_compare(False) == {"auto_compare_clipboard": False}
    c._hidden_by_focus = True
    assert c.set_auto_hide(False) == {"auto_hide_outside_poe2": False}
    assert c.toggle_visible() == {"visible": False}
    assert c.toggle_visible() == {"visible": True}


def test_controller_errors_urls_close_and_prefs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(oa, "IS_WINDOWS", False)
    monkeypatch.setattr(oa, "_http_post_json", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr(
        oa,
        "_http_get_json",
        lambda *_a, **_kw: {
            "preferences": {
                "auto_compare_clipboard": False,
                "auto_hide_outside_poe2": True,
                "opacity": 0.5,
                "click_through": True,
            }
        },
    )
    c = _make_controller(monkeypatch, tmp_path)
    win = _FakeWindow()
    c.attach_window(win)
    c._dispatch_ui_command("toggle_drawer", {"mode": "drawer"})
    assert any(e[0] == "js" for e in win.events)
    c.window = _FakeWindow(fail=RuntimeError("boom"))
    c._dispatch_ui_command("toggle_drawer", {"mode": "mini"})
    c.set_mode("compare")
    c.set_click_through(True)
    c.toggle_visible()
    opened: list[str] = []
    monkeypatch.setattr(oa.webbrowser, "open", lambda url: opened.append(url) or True)
    assert c.open_full_workspace() == {"ok": True}
    assert c.open_support_url() == {"ok": True}
    assert len(opened) == 2
    monkeypatch.setattr(oa.threading, "Timer", lambda _d, fn: SimpleNamespace(start=fn))
    c.window = _FakeWindow(fail=RuntimeError("destroy boom"))
    assert c.close_overlay() == {"ok": True}
    c.window = win
    assert c.close_overlay() == {"ok": True}
    assert ("destroy",) in win.events
    c._sync_preferences_from_server()
    assert c._opacity == 0.5 and c._auto_compare_clipboard is False and c._auto_hide_outside_poe2 is True


def test_controller_compare_and_hotkey_methods(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(oa, "IS_WINDOWS", False)
    c = _make_controller(monkeypatch, tmp_path)
    monkeypatch.setattr(oa, "_read_clipboard_text", lambda: "hello world")
    assert c.compare_clipboard_now()["ok"] is False

    monkeypatch.setattr(oa, "_read_clipboard_text", lambda: "Item Class: Bows")
    monkeypatch.setattr(oa, "_is_poe_item_text", lambda _t: True)
    monkeypatch.setattr(oa, "_http_post_json", lambda *_a, **_kw: None)
    assert c.compare_clipboard_now()["ok"] is False

    monkeypatch.setattr(oa, "_http_post_json", lambda *_a, **_kw: {"verdict": "keep"})
    assert c.compare_clipboard_now()["ok"] is True
    assert c._mode == "compare"

    assert c.get_hotkey()["ok"] is True
    assert c.set_hotkey(0x1B, 0, "Esc")["ok"] is False
    assert c.set_hotkey(0x75, 0, "F6")["ok"] is True
    assert c.reset_hotkey()["hotkey"]["vk"] == oa.DEFAULT_HOTKEY[0]
    assert c.pause_hotkey(True) == {"ok": True}


def test_controller_hotkey_and_styles_loop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    state, calls, _u32, _k32 = _install_fake_win32(monkeypatch)
    monkeypatch.setattr(oa.time, "sleep", lambda _s: None)
    monkeypatch.setattr(oa, "_http_get_json", lambda *_a, **_kw: {})
    monkeypatch.setattr(oa, "_http_post_json", lambda *_a, **_kw: {"ok": True})
    c = _make_controller(monkeypatch, tmp_path)
    win = _FakeWindow()
    c.attach_window(win)
    c.stop()
    c._init_styles_delayed()
    c._stop_event.clear()
    c._init_styles_delayed()
    assert any(name == "SetWindowPos" for name, _ in calls)

    hk_state = oa._HotkeyState()
    c._sync_hotkey_registration(hk_state)
    assert hk_state.registered == c._hotkey
    state["reg_ok"] = 0
    c._hotkey_paused = True
    c._sync_hotkey_registration(hk_state)
    assert hk_state.registered is None
    c._hotkey_paused = False
    c._sync_hotkey_registration(hk_state)
    assert hk_state.warned == c._hotkey
    state["reg_ok"] = 1
    state["peek_ok"] = 1

    def _stop_after_js(script: str) -> None:
        win.events.append(("js", script))
        c.stop()

    monkeypatch.setattr(win, "evaluate_js", _stop_after_js)
    c._stop_event.clear()
    c._hotkey_loop()
    assert any(e[0] == "js" for e in win.events)


def test_controller_clipboard_autohide_and_services(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    state, _calls, _u32, _k32 = _install_fake_win32(monkeypatch)
    monkeypatch.setattr(oa.time, "sleep", lambda _s: None)
    monkeypatch.setattr(oa, "_is_poe_item_text", lambda _t: True)
    monkeypatch.setattr(oa, "_http_post_json", lambda *_a, **_kw: {"ok": True})
    c = _make_controller(monkeypatch, tmp_path)
    c.attach_window(_FakeWindow())
    c._last_clip_seq = 0
    state["clip_seq"] = 1
    c._auto_compare_clipboard = True
    c._auto_hide_outside_poe2 = True
    c._hidden_by_focus = True
    c._poll_clipboard()
    assert not c._clip_compare_queue.empty()
    c._poll_auto_hide()
    assert c._hidden_by_focus is False
    state["fg_exe"] = "chrome.exe"
    state["fg_title"] = "Browser"
    c._poll_auto_hide()
    assert c._hidden_by_focus is True
    c._hidden_by_focus = False
    c._reassert_topmost(8)
    c._submit_queued_clip("item")
    c._stop_event.set()
    c._clipboard_and_focus_loop()
    started: list[object] = []
    monkeypatch.setattr(oa.threading, "Thread", lambda target, daemon=True: SimpleNamespace(start=lambda: started.append(target)))
    c.start_background_services()
    assert len(started) == 4


def test_overlay_bridge_forwarding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    _install_fake_win32(monkeypatch)
    c = _make_controller(monkeypatch, tmp_path)
    c.attach_window(_FakeWindow())
    bridge = oa.OverlayBridge(c)
    assert bridge.set_mode("mini")["mode"] == "mini"
    assert bridge.set_opacity(0.8)["opacity"] == 0.8
    assert bridge.set_click_through(False)["click_through"] is False
    assert bridge.set_auto_compare(True)["auto_compare_clipboard"] is True
    assert bridge.set_auto_hide(False)["auto_hide_outside_poe2"] is False
    assert bridge.get_hotkey()["ok"] is True
    assert bridge.set_hotkey(0x75, 0, "F6")["ok"] is True
    assert bridge.reset_hotkey()["ok"] is True
    assert bridge.pause_hotkey(False)["ok"] is True
    assert bridge.hide_overlay()["visible"] is False
    monkeypatch.setattr(oa, "_read_clipboard_text", lambda: "bad")
    monkeypatch.setattr(oa, "_is_poe_item_text", lambda _t: False)
    assert bridge.compare_clipboard_now()["ok"] is False
    monkeypatch.setattr(oa.webbrowser, "open", lambda _u: True)
    assert bridge.open_full_workspace()["ok"] is True
    assert bridge.open_support_url()["ok"] is True
    monkeypatch.setattr(oa.threading, "Timer", lambda _d, fn: SimpleNamespace(start=fn))
    assert bridge.close_overlay()["ok"] is True


def test_main_starts_overlay_and_terminates_backend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(oa, "LOG_PATH", tmp_path / "overlay.log")
    monkeypatch.setattr(oa.sys, "argv", ["overlay_app.py", "--port", "9100", "--mode", "drawer"])
    win = _FakeWindow()
    terminated: list[bool] = []

    class _FakeProc:
        def poll(self):
            return None

        def terminate(self):
            terminated.append(True)

    fake_webview = types.SimpleNamespace(
        create_window=lambda **_kw: win,
        start=lambda on_started, gui=None, debug=False: on_started(),
    )
    monkeypatch.setitem(sys.modules, "webview", fake_webview)
    monkeypatch.setattr(oa, "_configure_logging", lambda: None)
    monkeypatch.setattr(oa, "_ensure_backend_running", lambda _port: _FakeProc())
    monkeypatch.setattr(oa.OverlayController, "start_background_services", lambda self: None)
    oa.main()
    assert terminated == [True]


def test_main_exits_when_webview_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(oa, "LOG_PATH", tmp_path / "overlay.log")
    monkeypatch.setattr(oa.sys, "argv", ["overlay_app.py", "--port", "9100", "--mode", "drawer"])
    monkeypatch.setattr(oa, "_configure_logging", lambda: None)
    monkeypatch.setattr(oa.importlib, "import_module", lambda name: (_ for _ in ()).throw(ImportError("no webview")))
    with pytest.raises(SystemExit):
        oa.main()
