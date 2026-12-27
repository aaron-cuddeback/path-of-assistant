"""Behavioral coverage tests for cache, wiki, client_log, overlay_state, sessions, sandbox, and worker."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from redis.exceptions import RedisError

from app import cache as cache_mod
from app import client_log as client_log_mod
from app import overlay_state as overlay_mod
from app.pob_engine import worker as worker_mod
from app.security import pob_sandbox as sandbox_mod
from app.sessions import SessionStore, _load_build, _title_from_text
from app.tools import equip_compared as equip_mod
from app.tools import wiki as wiki_mod


class _FakeRedis:
    def __init__(self, *, fail_get: bool = False, fail_set: bool = False) -> None:
        self.store: dict[str, str | bytes] = {}
        self.fail_get = fail_get
        self.fail_set = fail_set
        self.closed = False

    async def get(self, key: str) -> str | bytes | None:
        if self.fail_get:
            raise RedisError("boom-get")
        return self.store.get(key)

    async def set(self, key: str, value: str, *, ex: int = 0) -> None:
        if self.fail_set:
            raise RedisError("boom-set")
        self.store[key] = f"{value}" if ex >= 0 else value

    async def aclose(self) -> None:
        self.closed = True


def test_cache_json_conversion_and_redis_url_parsing() -> None:
    converted = cache_mod._to_json_value({"a": [1, True, None, (2, 3)], 9: "nine"})
    assert converted == {"a": [1, True, None, "(2, 3)"], "9": "nine"}

    with pytest.raises(ValueError, match="Unsupported Redis URL scheme"):
        cache_mod._connect_redis_client("http://localhost:6379")

    tcp_client = cache_mod._connect_redis_client("rediss://user%40x:p%40ss@localhost:6380/2")
    assert tcp_client is not None
    unix_client = cache_mod._connect_redis_client("unix:///tmp/redis.sock")
    assert unix_client is not None


def test_ttl_cache_memory_expiry_and_eviction(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(cache_mod.time, "time", lambda: clock["now"])

    ttl = cache_mod.TTLCache(default_ttl=10, max_memory_items=2)
    ttl._redis_url = ""

    k1 = ttl.make_key("ns", "one")
    k2 = ttl.make_key("ns", "two")
    k3 = ttl.make_key("ns", "three")

    asyncio.run(ttl.set(k1, {"v": 1}))
    assert asyncio.run(ttl.get(k1)) == {"v": 1}

    clock["now"] = 1005.0
    asyncio.run(ttl.set(k2, [1, 2, 3]))
    assert asyncio.run(ttl.get(k2)) is None
    assert asyncio.run(ttl.get_json(k2)) == [1, 2, 3]

    # Full memory cache evicts oldest entry (k1) when neither is expired
    asyncio.run(ttl.set(k3, {"v": 3}))
    assert asyncio.run(ttl.get(k1)) is None
    assert asyncio.run(ttl.get(k3)) == {"v": 3}

    # Expiry clears stale entry on read and during eviction sweep
    clock["now"] = 1020.0
    assert asyncio.run(ttl.get(k3)) is None


def test_ttl_cache_redis_hit_fallback_and_close(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(cache_mod, "_connect_redis_client", lambda _url: fake)

    ttl = cache_mod.TTLCache(default_ttl=30)
    ttl._redis_url = "redis://localhost:6379/0"
    asyncio.run(ttl.set("k_str", {"ok": True}))
    fake.store["k_bytes"] = b'{"from_bytes": 7}'
    assert asyncio.run(ttl.get("k_str")) == {"ok": True}
    assert asyncio.run(ttl.get("k_bytes")) == {"from_bytes": 7}
    assert asyncio.run(ttl.get("missing_key")) is None

    # Redis GET/SET errors fall back cleanly to in-memory cache
    fake.fail_set = True
    asyncio.run(ttl.set("fallback_k", {"mem": 1}))
    fake.fail_get = True
    assert asyncio.run(ttl.get("fallback_k")) == {"mem": 1}

    asyncio.run(ttl.close())
    assert fake.closed is True

    # Initial connection failure disables _redis_url and falls back to memory
    broken_probe = _FakeRedis(fail_get=True)
    monkeypatch.setattr(cache_mod, "_connect_redis_client", lambda _url: broken_probe)
    ttl2 = cache_mod.TTLCache(default_ttl=30)
    ttl2._redis_url = "redis://localhost:6379/0"
    asyncio.run(ttl2.set("only_mem", {"x": 2}))
    assert ttl2._redis_url == ""
    assert asyncio.run(ttl2.get("only_mem")) == {"x": 2}


def test_wiki_html_to_markdown_and_search_and_page(monkeypatch: pytest.MonkeyPatch) -> None:
    sample_html = """
    <div id="toc"><h2>Contents</h2></div>
    <script>evil()</script>
    <h2>Mechanics<span class="mw-editsection">[edit | edit source]</span></h2>
    <p>First paragraph.<br>Second line.</p>
    <ul><li>Point A</li><li>Point B</li></ul>
    <table>
      <tr><th>Level</th><th>Damage</th></tr>
      <tr><td>1</td><td>10 | 20</td></tr>
      <tr><td></td><td></td></tr>
    </table>
    <div class="navbox">Hidden nav</div>
    """
    md = wiki_mod._html_to_markdown(sample_html)
    assert "## Mechanics" in md
    assert "evil()" not in md
    assert "Contents" not in md
    assert "Hidden nav" not in md
    assert "- Point A" in md
    assert "| 1 | 10 / 20 |" in md

    mem_cache = cache_mod.TTLCache(default_ttl=60)
    mem_cache._redis_url = ""
    monkeypatch.setattr(wiki_mod, "cache", mem_cache)

    assert asyncio.run(wiki_mod.search_poe2_wiki("   "))["results"] == []
    assert "error" in asyncio.run(wiki_mod.get_poe2_wiki_page("  "))

    responses: list[dict[str, object]] = [
        {"query": {"search": [{"title": "Spirit", "snippet": '<span class="searchmatch">Spirit</span> pool'}]}},
        {"error": {"code": "missingtitle"}},
        {"parse": {"title": "Spirit", "text": "<p>" + ("A" * 120) + "</p>"}},
    ]

    async def fake_fetch(_params: object) -> dict[str, object]:
        return responses.pop(0)

    monkeypatch.setattr(wiki_mod, "_fetch_wiki_json", fake_fetch)
    monkeypatch.setattr(wiki_mod, "get_settings", lambda: SimpleNamespace(max_page_chars=40))

    s1 = asyncio.run(wiki_mod.search_poe2_wiki("Spirit"))
    assert s1["cached"] is False
    assert s1["results"] == [{"title": "Spirit", "url": "https://www.poe2wiki.net/wiki/Spirit", "snippet": "Spirit pool"}]
    assert asyncio.run(wiki_mod.search_poe2_wiki("Spirit"))["cached"] is True

    missing = asyncio.run(wiki_mod.get_poe2_wiki_page("NoSuchPage"))
    assert "not found" in str(missing["error"])

    page = asyncio.run(wiki_mod.get_poe2_wiki_page("Spirit"))
    assert page["cached"] is False
    assert page["truncated"] is True
    assert "[...truncated for token budget]" in str(page["content"])
    assert asyncio.run(wiki_mod.get_poe2_wiki_page("Spirit"))["cached"] is True


def test_wiki_cargo_query_and_error_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    mem_cache = cache_mod.TTLCache(default_ttl=60)
    mem_cache._redis_url = ""
    monkeypatch.setattr(wiki_mod, "cache", mem_cache)

    calls: list[dict[str, object]] = []

    async def fake_fetch(params: dict[str, str | int]) -> dict[str, object]:
        calls.append(dict(params))
        return {"cargoquery": [{"title": {"name": "Widowhail", "rarity": "Unique"}}]}

    monkeypatch.setattr(wiki_mod, "_fetch_wiki_json", fake_fetch)
    out = asyncio.run(
        wiki_mod.query_poe2_items(name="Widow's", item_class="Bows", rarity="Unique", stat_contains="Quiver", limit=4)
    )
    assert out["count"] == 1
    # Second identical call hits TTLCache without calling _fetch_wiki_json again
    out_cached = asyncio.run(
        wiki_mod.query_poe2_items(name="Widow's", item_class="Bows", rarity="Unique", stat_contains="Quiver", limit=4)
    )
    assert out_cached["count"] == 1
    assert len(calls) == 1

    skills_out = asyncio.run(
        wiki_mod.query_poe2_skills(name="Spark", item_class_restriction="Wand", stat_contains="Projectile")
    )
    assert skills_out["count"] == 1

    async def failing_fetch(_params: object) -> dict[str, object]:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(wiki_mod, "_fetch_wiki_json", failing_fetch)
    err_items = asyncio.run(wiki_mod.query_poe2_items(name="UncachedFailure"))
    assert err_items["items"] == []
    assert "Cargo items query failed" in str(err_items["error"])

    err_skills = asyncio.run(wiki_mod.query_poe2_skills(name="UncachedSkillFailure"))
    assert err_skills["skills"] == []
    assert "Cargo skills query failed" in str(err_skills["error"])


def test_client_log_discovery_parsing_and_rotation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    steamapps = tmp_path / ".steam" / "steam" / "steamapps"
    steamapps.mkdir(parents=True)
    ext_lib = tmp_path / "ext_steam_lib"
    poe_logs = ext_lib / "steamapps" / "common" / "Path of Exile 2" / "logs"
    poe_logs.mkdir(parents=True)
    client_txt = poe_logs / "Client.txt"
    client_txt.write_text("", encoding="utf-8")

    ext_lib_vdf = str(ext_lib).replace("\\", "\\\\")
    vdf_text = f'"libraryfolders" {{ "0" {{ "path" "{ext_lib_vdf}" }} }}'
    (steamapps / "libraryfolders.vdf").write_text(vdf_text, encoding="utf-8")
    monkeypatch.setattr(client_log_mod.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.delenv("POE2_CLIENT_TXT", raising=False)

    libs = client_log_mod._discover_steam_libraries()
    assert ext_lib in libs
    assert client_log_mod.detect_client_txt_path("") == client_txt
    assert client_log_mod.detect_client_txt_path(str(client_txt)) == client_txt

    assert client_log_mod.parse_client_log_line("not a log line") is None
    assert client_log_mod.parse_client_log_line("   ") is None
    zone_ev = client_log_mod.parse_client_log_line(
        "2026/05/01 12:00:00 123 456 [INFO Client 99] : You have entered Clearfell Encampment."
    )
    assert zone_ev is not None and zone_ev["event"] == "zone_entered"
    lvl_ev = client_log_mod.parse_client_log_line(
        "2026/05/01 12:01:00 123 456 [INFO Client 99] : Hero (Ranger) is now level 42"
    )
    assert lvl_ev is not None and lvl_ev["character_level"] == 42
    area_ev = client_log_mod.parse_client_log_line(
        '2026/05/01 12:02:00 123 456 [DEBUG Client 99] Generating level 65 area "G2_1"'
    )
    assert area_ev is not None and area_ev["event"] == "area_generated"

    watcher = client_log_mod.ClientLogWatcher(configured_path=str(client_txt))
    changed0, st0 = watcher.poll()
    assert changed0 is True and st0["found"] is True

    client_txt.write_text(
        '2026/05/01 12:04:00 1 2 [DEBUG Client 1] Generating level 33 area "G3_2"\n'
        "2026/05/01 12:05:00 1 2 [INFO Client 1] : You have entered The Dreadnought.\n"
        "2026/05/01 12:06:00 1 2 [INFO Client 1] : Hero (Ranger) is now level 34\n",
        encoding="utf-8",
    )
    changed1, st1 = watcher.poll()
    assert changed1 is True and st1["zone"] == "The Dreadnought"
    assert st1["area_level"] == 33 and st1["character_level"] == 34
    assert len(watcher.state.recent_zones) == 1

    # File truncation / rotation resets _offset
    client_txt.write_bytes(b"short\n")
    watcher.poll()
    assert watcher._offset == len(b"short\n")

    missing_state = watcher.set_path(str(tmp_path / "missing" / "Client.txt"))
    assert missing_state["found"] is True  # falls back to auto-detected Steam library Client.txt


def test_overlay_state_prefs_queue_overflow_and_config(tmp_path: Path) -> None:
    prefs_file = tmp_path / "prefs.json"
    prefs_file.write_text("not-json", encoding="utf-8")
    assert overlay_mod.load_preferences(prefs_file) == overlay_mod.DEFAULT_PREFS

    prefs_file.write_text("[1, 2]", encoding="utf-8")
    assert overlay_mod.load_preferences(prefs_file) == overlay_mod.DEFAULT_PREFS

    prefs_file.write_text(json.dumps({"auto_compare_clipboard": False, "opacity": 0.1}), encoding="utf-8")
    loaded = overlay_mod.load_preferences(prefs_file)
    assert loaded["auto_compare_clipboard"] is False
    assert loaded["opacity"] == 0.35

    client_txt = tmp_path / "Client.txt"
    client_txt.write_text("", encoding="utf-8")
    assert overlay_mod.validate_client_txt_path("") == ""
    assert overlay_mod.validate_client_txt_path(str(client_txt)) == str(client_txt)
    with pytest.raises(ValueError, match="Client.txt"):
        overlay_mod.validate_client_txt_path(str(tmp_path / "other.txt"))
    with pytest.raises(ValueError, match="not found"):
        overlay_mod.validate_client_txt_path(str(tmp_path / "absent" / "Client.txt"))

    hub = overlay_mod.OverlayHub(prefs_path=prefs_file)
    q = hub.subscribe()
    for idx in range(70):
        hub.publish("ping", {"i": idx})
    assert q.qsize() == 64
    hub.unsubscribe(q)

    updated = hub.update_config(
        client_txt_path=str(client_txt),
        auto_compare_clipboard=True,
        auto_hide_outside_poe2=True,
        opacity=0.8,
        click_through=True,
    )
    assert hub.preferences["opacity"] == 0.8 and hub.preferences["click_through"] is True
    assert updated["preferences"] == hub.preferences
    hub.poll_client_log()


def test_session_store_cli_usage_guides_and_squire_gear(tmp_path: Path) -> None:
    assert _load_build('{"x": Infinity}') == {"x": None}
    with pytest.raises(ValueError):
        _load_build("{broken")
    long_title = _title_from_text("How should I scale my Lightning Arrow Deadeye into tier fifteen maps right now?")
    assert long_title.endswith("…")

    store = SessionStore(db_path=tmp_path / "full_sessions.db")
    store.record_cli_request("gemini", "gemini-3.5-flash")
    counts = store.cli_request_counts()
    assert len(counts) == 1 and counts[0]["provider"] == "gemini"
    store.clear_cli_requests()
    assert store.cli_request_counts() == []

    assert store.get_latest_build_for_env("general") is None
    s1 = store.create_session(env_key="env-deadeye", env_title="Deadeye", loaded_build={"title": "LA"})
    s2 = store.create_session(env_key="env-deadeye", env_title="Deadeye")
    assert s2["loaded_build"] == {"title": "LA"}

    store.set_guide(s1, {"stages": ["Act 1"]})
    assert store.get_guide(s2) == {"stages": ["Act 1"]}
    store.set_guide(s1, None)
    assert store.get_guide(s1) is None

    store.set_squire_gear(s1, {"helmet": {"name": "Crown"}})
    assert store.get_squire_gear(s2) == {"helmet": {"name": "Crown"}}
    store.set_squire_gear(s1, None)
    assert store.get_squire_gear(s1) == {}


def test_session_store_agy_messages_and_auto_memory(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "memory_sessions.db")
    s1 = store.create_session(env_key="env-deadeye", env_title="Deadeye", loaded_build={"title": "LA"})
    s2 = store.create_session(env_key="env-deadeye", env_title="Deadeye")

    store.set_agy_state(s1["id"], "conv-1", "hash-1")
    assert store.get_session(s1["id"])["agy_conversation_id"] == "conv-1"
    store.clear_agy_state(s1["id"])
    assert store.get_session(s1["id"])["agy_conversation_id"] == ""

    store.append_message(
        s1["id"],
        "assistant",
        "Answer",
        sources=[{"url": "https://www.poe2wiki.net"}],
        comparisons=[{"verdict": "upgrade"}],
        statuses=["Searching"],
        passive_plan={"points": 3},
    )
    msgs = store.get_messages(s1["id"])
    assert len(msgs) == 1 and msgs[0]["passive_plan"] == {"points": 3}

    merged = store.merge_auto_memory(
        s1["id"],
        class_name="Ranger",
        ascendancy="Deadeye",
        passive_nodes=["Acrobatics", "acrobatics"],
        parsed_items=[{"name": "Storm Bow", "mods": ["a", "b"]}, {"name": "Storm Bow", "mods": ["c"]}],
        user_text_for_title="Best quiver stats for Lightning Arrow?",
    )
    assert merged is not None
    assert merged["character_memory"]["class_name"] == "Ranger"
    assert merged["character_memory"]["passive_nodes"] == ["Acrobatics"]
    assert len(merged["character_memory"]["equipped_items"]) == 1
    assert merged["title"] == "Best quiver stats for Lightning Arrow?"

    assert store.update_session("nonexistent", title="X") is None
    assert store.merge_auto_memory("nonexistent", class_name="Witch") is None
    assert store.delete_session(s1["id"]) is True
    assert store.delete_session(s2["id"]) is True


def test_equip_compared_loopback_and_error_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("POA_API_URL", "https://remote.example.com")
    out = equip_mod.post_to_app("/api/x", {"a": 1}, None, "Nothing done")
    assert out["error"] == "bad_api_address"

    monkeypatch.delenv("POA_API_URL", raising=False)
    monkeypatch.setenv("PORT", "9876")
    assert equip_mod.default_api_base() == "http://127.0.0.1:9876"

    tok_file = tmp_path / "tok"
    tok_file.write_text("secret-tok\n", encoding="utf-8")
    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    monkeypatch.setenv("POA_TOKEN_FILE", str(tok_file))
    req = equip_mod._build_loopback_request("http://127.0.0.1:8765", "/api/test", {"k": "v"})
    assert req is not None and req.get_header("X-poa-token") == "secret-tok"


def test_pob_sandbox_linux_mounts_and_windows_job_unit_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    a = tmp_path / "parent"
    b = a / "child"
    b.mkdir(parents=True)
    assert sandbox_mod._is_under(b, a) is True
    assert sandbox_mod._is_under(a, a) is False
    assert sandbox_mod._dedupe_paths([a, b], collapse_nested=True) == [a.resolve()]
    assert len(sandbox_mod._dedupe_paths([a, b], collapse_nested=False)) == 2

    status_ok = tmp_path / "status_ok"
    status_ok.write_text("Name:\tpython\nNoNewPrivs:\t1\n", encoding="utf-8")
    assert sandbox_mod._read_no_new_privs(status_ok) == "1"
    with pytest.raises(sandbox_mod.PobSandboxUnavailableError):
        sandbox_mod._read_no_new_privs(tmp_path / "missing_status")

    # Unit-test apply_linux_fs_isolation with fake libc
    mount_calls: list[tuple[object, ...]] = []

    class _FakeLibc:
        def mount(self, *args: object) -> int:
            mount_calls.append(args)
            return 0

        def umount2(self, dst: object, flags: int) -> int:
            mount_calls.append(("umount2", dst, flags))
            return 0

    monkeypatch.setattr(sandbox_mod.sys, "platform", "linux")
    monkeypatch.setattr(sandbox_mod, "_preserved_mount_flags", lambda _p: 0)
    monkeypatch.setattr(sandbox_mod, "_pick_stage_parent", lambda _m: tmp_path)
    monkeypatch.setattr(sandbox_mod, "_load_linux_mount_libc", lambda: _FakeLibc())
    mask_dir = tmp_path / "fake_home"
    ro_sub = mask_dir / "ro"
    rw_sub = mask_dir / "rw"
    ro_sub.mkdir(parents=True)
    rw_sub.mkdir(parents=True)
    sandbox_mod.apply_linux_fs_isolation([mask_dir], [ro_sub], [rw_sub])
    assert any(call[0] == "umount2" for call in mount_calls)


def test_pob_sandbox_windows_job_helpers_with_mock_kernel32(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[object] = []

    class _FakeCFunction:
        def __init__(self, fn):
            self._fn = fn
            self.argtypes: list[object] = []
            self.restype: object = None

        def __call__(self, *args: object) -> object:
            return self._fn(*args)

    def _first_thread(_snap: object, entry_ptr: object) -> int:
        entry = entry_ptr._obj
        entry.th32OwnerProcessID = 4242
        entry.th32ThreadID = 77
        return 1

    k32 = SimpleNamespace(
        CreateJobObjectW=_FakeCFunction(lambda _a, _b: 900),
        SetInformationJobObject=_FakeCFunction(lambda *_a: 1),
        OpenProcess=_FakeCFunction(lambda *_a: 800),
        AssignProcessToJobObject=_FakeCFunction(lambda *_a: 1),
        CloseHandle=_FakeCFunction(lambda h: closed.append(h) or 1),
        CreateToolhelp32Snapshot=_FakeCFunction(lambda *_a: 700),
        OpenThread=_FakeCFunction(lambda *_a: 600),
        ResumeThread=_FakeCFunction(lambda _th: 1),
        Thread32First=_FakeCFunction(_first_thread),
        Thread32Next=_FakeCFunction(lambda *_a: 0),
    )
    monkeypatch.setattr(sandbox_mod.sys, "platform", "win32")
    monkeypatch.setattr(sandbox_mod.ctypes, "windll", SimpleNamespace(kernel32=k32), raising=False)

    job = sandbox_mod.attach_windows_job_object(SimpleNamespace(pid=4242))
    assert job == 900
    sandbox_mod.close_windows_job_object(job)
    assert len(closed) >= 4


def test_worker_luajit_discovery_and_path_containment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "pob_root"
    sub = root / "Modules" / "Main.lua"
    sub.parent.mkdir(parents=True)
    sub.write_text("-- ok", encoding="utf-8")

    assert worker_mod._is_safe_relative_pob_path(root.resolve(), b"Modules/Main.lua") is True
    assert worker_mod._is_safe_relative_pob_path(root.resolve(), None) is False
    assert worker_mod._is_safe_relative_pob_path(root.resolve(), b"../escape.lua") is False
    assert worker_mod._is_safe_relative_pob_path(root.resolve(), b"/etc/passwd") is False
    assert worker_mod._is_safe_relative_pob_path(root.resolve(), b"C:/Windows/win.ini") is False
    assert worker_mod._is_safe_relative_pob_path(root.resolve(), b"bad\x00path") is False

    fake_dll = root / "lua51.dll"
    fake_dll.write_text("dll", encoding="utf-8")
    assert worker_mod._find_win32_luajit(root) == str(fake_dll)
    assert worker_mod._find_win32_luajit(None) is None

    monkeypatch.setenv("POB2_LUAJIT_LIB", str(fake_dll))
    assert worker_mod._find_env_luajit() == str(fake_dll)

    plain = Path("/tmp/plain_ascii")
    assert worker_mod._ascii_path(plain) == str(plain)
    assert worker_mod._ascii_path(Path("/tmp/türkçe_yol")) is None


def test_equip_compared_http_and_url_error_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import io
    import urllib.error
    import urllib.request

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "server_port.txt").write_text("9123\n", encoding="utf-8")
    monkeypatch.setattr(equip_mod, "__file__", str(tmp_path / "app" / "tools" / "equip_compared.py"))
    monkeypatch.delenv("POA_API_URL", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    assert equip_mod.default_api_base() == "http://127.0.0.1:9123"

    def _raise_http_json(_req: object, timeout: float = 0) -> object:
        import email.message

        body = io.BytesIO(b'{"detail": "Session missing"}')
        raise urllib.error.HTTPError("http://127.0.0.1:9123/api/x", 404, "Not Found", email.message.Message(), body)

    monkeypatch.setattr(urllib.request, "urlopen", _raise_http_json)
    err404 = equip_mod.equip_last_compared("sid-1", slot="leftRing", api_base="http://127.0.0.1:9123")
    assert err404["error"] == "server_error" and "Session missing" in str(err404["message"])

    def _raise_url_err(_req: object, timeout: float = 0) -> object:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", _raise_url_err)
    unreachable = equip_mod.equip_last_compared("sid-1", api_base="http://127.0.0.1:9123")
    assert unreachable["error"] == "backend_unreachable"


def test_worker_luajit_wrapper_and_macos_discovery(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.ai import mcp_chat

    # mcp_chat _as_int and _extract_image_parts
    assert mcp_chat._as_int(True) == 1
    assert mcp_chat._as_int(4.9) == 4
    assert mcp_chat._as_int("42") == 42
    assert mcp_chat._as_int("bad") == 0
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n")
    txt = tmp_path / "ignore.txt"
    txt.write_text("no", encoding="utf-8")
    parts = mcp_chat._extract_image_parts([str(img), str(txt), str(tmp_path / "missing.png")])
    assert len(parts) == 1

    # macOS bundled LuaJIT discovery & _try_load_first_cdll
    frameworks = tmp_path / "App" / "Contents" / "Frameworks"
    install_dir = tmp_path / "App" / "Contents" / "Resources" / "src"
    frameworks.mkdir(parents=True)
    install_dir.mkdir(parents=True)
    dylib = frameworks / "libluajit-5.1.2.dylib"
    dylib.write_text("macho", encoding="utf-8")

    class _StubCFunction:
        def __init__(self, fn):
            self._fn = fn
            self.argtypes: list[object] = []
            self.restype: object = None

        def __call__(self, *args: object) -> object:
            return self._fn(*args)

    class _FakeLuaCDLL:
        def __init__(self) -> None:
            self.luaL_newstate = _StubCFunction(lambda: 101)
            self.luaL_openlibs = _StubCFunction(lambda _s: None)
            self.luaL_loadbuffer = _StubCFunction(lambda *_a: 0)
            self.lua_pcall = _StubCFunction(lambda *_a: 0)
            self.lua_tolstring = _StubCFunction(lambda *_a: b'{"ok": true}')
            self.lua_settop = _StubCFunction(lambda *_a: None)
            self.lua_getfield = _StubCFunction(lambda *_a: None)
            self.lua_setfield = _StubCFunction(lambda *_a: None)
            self.lua_pushlstring = _StubCFunction(lambda *_a: None)
            self.lua_pushboolean = _StubCFunction(lambda *_a: None)
            self.lua_pushcclosure = _StubCFunction(lambda *_a: None)

    fake_cdll = _FakeLuaCDLL()
    monkeypatch.setattr(worker_mod.sys, "platform", "darwin")
    monkeypatch.setattr(worker_mod.ctypes, "CDLL", lambda path, **_kw: fake_cdll)
    assert worker_mod._find_macos_bundled_luajit(install_dir) == str(dylib)

    lua = worker_mod.LuaJit(install_dir, luajit_lib=str(dylib))
    lua.register_path_checker(install_dir)
    lua.set_global_string("POA_TEST", "hello")
    lua.run("return 1")
    assert lua.call("poa_fn", "{}") == '{"ok": true}'
    assert lua._error() == '{"ok": true}'


def test_pob_sandbox_cross_platform_specs_and_fail_closed_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sandbox_mod.Path, "home", staticmethod(lambda: tmp_path))
    install_dir = tmp_path / "pob_install"
    luajit_dir = tmp_path / "luajit"
    user_dir = tmp_path / "u"
    install_dir.mkdir()
    luajit_dir.mkdir()
    user_dir.mkdir()
    luajit_in_home = luajit_dir / "libluajit.so"
    luajit_in_home.write_text("so", encoding="utf-8")
    monkeypatch.setattr(sandbox_mod.sys, "platform", "linux")
    args = sandbox_mod.build_linux_fs_args(
        install_dir, user_dir=user_dir, luajit_lib=str(luajit_in_home), extra_ro=[install_dir]
    )
    assert "--mask-dir" in args and "--allow-ro" in args and "--allow-rw" in args

    # Missing unshare fails closed on Linux
    monkeypatch.setattr(sandbox_mod.shutil, "which", lambda _cmd: None)
    with pytest.raises(sandbox_mod.PobSandboxUnavailableError, match="unshare"):
        sandbox_mod.sandbox_spawn_spec("/usr/bin/python3", ["worker.py"])

    # macOS and Windows spawn specs and verification
    monkeypatch.setattr(sandbox_mod.sys, "platform", "darwin")
    mac_spec = sandbox_mod.sandbox_spawn_spec("/usr/bin/python3", ["worker.py"])
    assert mac_spec.preexec_fn is not None

    monkeypatch.setattr(sandbox_mod.sys, "platform", "win32")
    win_spec = sandbox_mod.sandbox_spawn_spec("python.exe", ["worker.py"])
    assert win_spec.creationflags != 0


def test_pob_sandbox_windows_job_assign_failure_closes_handles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_mod.sys, "platform", "win32")
    closed: list[object] = []

    class _Fn:
        def __init__(self, fn):
            self._fn = fn
            self.argtypes: list[object] = []
            self.restype: object = None

        def __call__(self, *a: object) -> object:
            return self._fn(*a)

    k32_fail = SimpleNamespace(
        CreateJobObjectW=_Fn(lambda _a, _b: 500),
        SetInformationJobObject=_Fn(lambda *_a: 1),
        OpenProcess=_Fn(lambda *_a: 400),
        AssignProcessToJobObject=_Fn(lambda *_a: 0),
        CloseHandle=_Fn(lambda h: closed.append(h) or 1),
        CreateToolhelp32Snapshot=_Fn(lambda *_a: 0),
        Thread32First=_Fn(lambda *_a: 0),
        Thread32Next=_Fn(lambda *_a: 0),
        OpenThread=_Fn(lambda *_a: 0),
        ResumeThread=_Fn(lambda *_a: 0),
    )
    monkeypatch.setattr(sandbox_mod.ctypes, "windll", SimpleNamespace(kernel32=k32_fail), raising=False)
    terminated: list[bool] = []
    proc_stub = SimpleNamespace(pid=99, kill=lambda: terminated.append(True))
    with pytest.raises(sandbox_mod.PobSandboxUnavailableError, match="AssignProcessToJobObject"):
        sandbox_mod.attach_windows_job_object(proc_stub)
    assert 500 in closed and 400 in closed

