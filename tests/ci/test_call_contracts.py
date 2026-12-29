"""In-process contract and regression tests for scripts/check_call_contracts.py."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TypeGuard

import pytest

REPO = Path(__file__).resolve().parents[2]
_CheckFn = Callable[[Path], tuple[int, list[str]]]
_MainFn = Callable[[], int]


def _is_check_fn(obj: object) -> TypeGuard[_CheckFn]:
    return callable(obj)


def _is_main_fn(obj: object) -> TypeGuard[_MainFn]:
    return callable(obj)


def _check_fn(load_script: Callable[[str], ModuleType]) -> _CheckFn:
    fn: object = getattr(load_script("check_call_contracts"), "check_call_contracts", None)
    if not _is_check_fn(fn):
        raise AssertionError("check_call_contracts missing")
    return fn


def _main_fn(load_script: Callable[[str], ModuleType]) -> _MainFn:
    fn: object = getattr(load_script("check_call_contracts"), "main", None)
    if not _is_main_fn(fn):
        raise AssertionError("main missing")
    return fn


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def test_call_contracts_pass_on_head_and_cli(
    load_script: Callable[[str], ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    count, violations = _check_fn(load_script)(REPO)
    assert count >= 150 and violations == []
    monkeypatch.setattr(sys, "argv", ["check_call_contracts.py", "--root", str(REPO)])
    assert _main_fn(load_script)() == 0
    assert f"CALL_CONTRACTS_OK files={count}" in capsys.readouterr().out


def test_catches_b0f14e9_slot_trade_link_bare_star(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/__init__.py": "",
            "backend/app/weighted_trade.py": (
                "async def slot_trade_link(\n"
                "    build_xml: str, slot: str, extra: dict[str, object], fallback: object, *, build_link: object\n"
                ") -> dict[str, object]:\n"
                "    return {}\n"
            ),
            "backend/app/main.py": (
                "from app.weighted_trade import slot_trade_link\n"
                "async def call_it() -> None:\n"
                "    await slot_trade_link('<xml/>', 'Ring', {}, None, lambda spec: spec)\n"
            ),
        },
    )
    _, violations = _check_fn(load_script)(tmp_path)
    assert len(violations) == 1
    msg = violations[0]
    assert "backend/app/main.py:3:" in msg and "backend/app/weighted_trade.py:1" in msg
    assert "5 positional args > max 4" in msg and "do NOT insert bare '*'" in msg
    monkeypatch.setattr(sys, "argv", ["check_call_contracts.py", "--root", str(tmp_path)])
    assert _main_fn(load_script)() == 1
    assert "slot_trade_link" in capsys.readouterr().err


def test_catches_fe6eeb2_session_store_bare_star(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/__init__.py": "",
            "backend/app/sessions.py": (
                "class SessionStore:\n"
                "    def __init__(self, path: str) -> None:\n"
                "        self.path = path\n"
                "    def create_session(self, title: str = 'New', *, character_memory: object = None) -> dict[str, object]:\n"
                "        return {}\n"
            ),
            "backend/tests/test_sessions.py": (
                "from app.sessions import SessionStore\n"
                "def test_pos() -> None:\n"
                "    store = SessionStore('db.sqlite')\n"
                "    store.create_session('a', 'b')\n"
            ),
        },
    )
    _, violations = _check_fn(load_script)(tmp_path)
    assert len(violations) == 1
    msg = violations[0]
    assert "backend/tests/test_sessions.py:4:" in msg and "backend/app/sessions.py:4" in msg
    assert "2 positional args > max 1" in msg and "do NOT insert bare '*'" in msg


def test_catches_a849c2e_overlay_state_record_comparison_bare_star(
    tmp_path: Path, load_script: Callable[[str], ModuleType]
) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/__init__.py": "",
            "backend/app/overlay_state.py": (
                "class OverlayState:\n"
                "    def record_comparison(\n"
                "        self, raw_text: str, comparison: dict[str, object], *, source: str = 'manual', update: bool = False\n"
                "    ) -> dict[str, object]:\n"
                "        return {}\n"
            ),
            "backend/tests/test_overlay.py": (
                "from app.overlay_state import OverlayState\n"
                "def test_record() -> None:\n"
                "    state = OverlayState()\n"
                "    state.record_comparison('raw', {}, 'manual', True)\n"
            ),
        },
    )
    _, violations = _check_fn(load_script)(tmp_path)
    assert len(violations) == 1
    msg = violations[0]
    assert "backend/tests/test_overlay.py:4:" in msg and "backend/app/overlay_state.py:2" in msg
    assert "4 positional args > max 2" in msg and "do NOT insert bare '*'" in msg


def test_catches_3e836c2_dropped_translate_item_offline_export(
    tmp_path: Path, load_script: Callable[[str], ModuleType]
) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/__init__.py": "",
            "backend/app/agent.py": "BASE_PROMPT = 'ok'\n",
            "backend/tests/test_chat_defects.py": (
                "import app.agent as agent\n"
                "from app.agent import translate_item_offline\n"
                "def test_offline() -> None:\n"
                "    _ = agent.translate_item_offline('raw')\n"
                "    _ = translate_item_offline('raw')\n"
            ),
        },
    )
    _, violations = _check_fn(load_script)(tmp_path)
    assert len(violations) == 2
    assert any("backend/tests/test_chat_defects.py:2: missing export 'translate_item_offline'" in v for v in violations)
    assert any("backend/tests/test_chat_defects.py:4: missing export 'translate_item_offline'" in v for v in violations)


def test_type_alias_protocol_starred_and_stdlib_have_zero_false_positives(
    tmp_path: Path, load_script: Callable[[str], ModuleType]
) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/__init__.py": "",
            "backend/app/cache.py": (
                "from typing import Protocol\n"
                "type JsonValue = dict[str, 'JsonValue'] | list['JsonValue'] | str | int | float | bool | None\n"
                "class StorePort(Protocol):\n"
                "    def put(self, key: str, *, ttl: int = 1) -> None: ...\n"
                "class ConcreteStore:\n"
                "    @staticmethod\n"
                "    def ping(host: str) -> bool:\n"
                "        return bool(host)\n"
                "    def put(self, key: str, val: JsonValue = None) -> None:\n"
                "        pass\n"
            ),
            "backend/app/wiki.py": (
                "import json\n"
                "import os\n"
                "from app.cache import ConcreteStore, JsonValue, StorePort\n"
                "def run(port: StorePort, args: list[str]) -> JsonValue:\n"
                "    port.put('k', 1)\n"
                "    store: ConcreteStore = ConcreteStore()\n"
                "    store.put('k', None)\n"
                "    store.put(*args)\n"
                "    _ = ConcreteStore.ping('localhost')\n"
                "    _ = os.close\n"
                "    _ = json.loads('{}')\n"
                "    return None\n"
            ),
        },
    )
    count, violations = _check_fn(load_script)(tmp_path)
    assert count == 3 and violations == []


def test_conditional_class_methods_are_indexed(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/cache.py": (
                "import sys\n"
                "class Store:\n"
                "    if sys.platform == 'win32':\n"
                "        def save(self, key: str) -> None:\n"
                "            pass\n"
                "    else:\n"
                "        def save(self, key: str) -> None:\n"
                "            pass\n"
                "    try:\n"
                "        def flush(self) -> None:\n"
                "            pass\n"
                "    except RuntimeError:\n"
                "        pass\n"
            ),
            "backend/app/wiki.py": (
                "from app.cache import Store\n"
                "def run() -> None:\n"
                "    s = Store()\n"
                "    s.save('a', 'extra')\n"
                "    s.flush('extra')\n"
            ),
        },
    )
    _count, violations = _check_fn(load_script)(tmp_path)
    assert len(violations) == 2
    assert any("save" in v for v in violations)
    assert any("flush" in v for v in violations)


def test_conditional_class_method_branch_merge(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/cache.py": (
                "import sys\n"
                "class Store:\n"
                "    def opt(self, a: str, *args: str) -> None:\n"
                "        pass\n"
                "    if sys.platform == 'win32':\n"
                "        def opt(self, a: str) -> None:\n"
                "            pass\n"
                "    def opt_closed(self, a: str, *args: str) -> None:\n"
                "        pass\n"
                "    if sys.platform == 'win32':\n"
                "        def opt_closed(self, a: str) -> None:\n"
                "            pass\n"
                "    def opt_closed(self, a: str) -> None:\n"
                "        pass\n"
                "    if sys.platform == 'win32':\n"
                "        def flex_branch(self, a: str) -> None:\n"
                "            pass\n"
                "        def flex_over(self, a: str) -> None:\n"
                "            pass\n"
                "        def widen(self, a: str) -> None:\n"
                "            pass\n"
                "    else:\n"
                "        def flex_branch(self, a: str, *args: str) -> None:\n"
                "            pass\n"
                "        def flex_over(self, a: str, *args: str) -> None:\n"
                "            pass\n"
                "        def widen(self, a: str, b: str) -> None:\n"
                "            pass\n"
                "    def flex_over(self, a: str) -> None:\n"
                "        pass\n"
            ),
            "backend/app/wiki.py": (
                "from app.cache import Store\n"
                "def run() -> None:\n"
                "    s = Store()\n"
                "    s.opt('a', 'b', 'c')\n"
                "    s.opt_closed('a', 'extra')\n"
                "    s.flex_branch('a', 'b', 'c')\n"
                "    s.flex_over('a', 'extra')\n"
                "    s.widen('a', 'b')\n"
                "    s.widen('a', 'b', 'extra')\n"
            ),
        },
    )
    _count, violations = _check_fn(load_script)(tmp_path)
    flagged = {name for name in ("opt_closed", "flex_over", "widen") if any(name in v for v in violations)}
    assert len(violations) == 3 and flagged == {"opt_closed", "flex_over", "widen"}


def test_try_intermediate_escape_and_nested_finally(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    _write_files(
        tmp_path,
        {
            "backend/app/cache.py": (
                "def maybe_raise() -> None:\n    pass\n"
                "class Store:\n"
                "    try:\n"
                "        def mid(self, a: str, b: str) -> None:\n            pass\n"
                "        maybe_raise()\n"
                "        def mid(self, a: str) -> None:\n            pass\n"
                "    except Exception:\n"
                "        pass\n"
                "    try:\n"
                "        try:\n"
                "            def nest(self, a: str, b: str) -> None:\n                pass\n"
                "            maybe_raise()\n"
                "            def nest(self, a: str) -> None:\n                pass\n"
                "        finally:\n"
                "            pass\n"
                "    except Exception:\n"
                "        pass\n"
                "    try:\n"
                "        def closed(self, a: str, b: str) -> None:\n            pass\n"
                "        maybe_raise()\n"
                "    except Exception:\n"
                "        pass\n"
                "    def closed(self, a: str) -> None:\n        pass\n"
            ),
            "backend/app/wiki.py": (
                "from app.cache import Store\n"
                "def run() -> None:\n"
                "    s = Store()\n"
                "    s.mid('a', 'b')\n"
                "    s.nest('a', 'b')\n"
                "    s.closed('a', 'b')\n"
            ),
        },
    )
    _count, violations = _check_fn(load_script)(tmp_path)
    assert len(violations) == 1 and "closed" in violations[0]
