from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import TypeGuard

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "sessions.db"
CLI_USAGE_WINDOW_S = 7 * 24 * 3600
MAX_SAVED_RATINGS = 50
TITLE_MAX_CHARS = 46
_DEFAULT_SESSION_TITLES = frozenset({"New Build Session", "Yeni Build Oturumu"})


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val):
        return None
    return {str(k): v for k, v in val.items()}


def default_character_memory() -> dict[str, object]:
    return {
        "class_name": "",
        "ascendancy": "",
        "level_or_stage": "",
        "main_skills": [],
        "equipped_items": [],
        "passive_nodes": [],
        "notes": "",
    }


def _title_from_text(text: str, limit: int = TITLE_MAX_CHARS) -> str:
    """Session title from the user's first message: its first line, cut at a word boundary."""
    lines = (text or "").split("Item Class:")[0].strip().splitlines()
    clean = " ".join(lines[0].split()) if lines else ""
    if len(clean) <= limit:
        return clean
    head = clean[:limit]
    # Cut at the last space unless that would throw away most of the title (one very long word).
    if not clean[limit].isspace() and " " in head[limit // 2 :]:
        head = head[: head.rindex(" ")]
    return head.rstrip(" ,;:.-") + "…"


def _load_build(raw: str) -> dict[str, object] | None:
    """A stored build. Older imports could store Infinity (immune builds), which no response can carry."""
    try:
        parsed: object = json.loads(raw, parse_constant=lambda _: None)
    except (ValueError, TypeError):
        return None
    return _as_str_dict(parsed)


def _parse_json_dict_or_empty(raw: str) -> dict[str, object]:
    try:
        parsed: object = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return _as_str_dict(parsed) or {}


def _parse_json_list(raw: str) -> list[object]:
    try:
        parsed: object = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return list(parsed) if _is_obj_list(parsed) else []


def _parse_optional_json_dict(raw: str) -> dict[str, object] | None:
    if not raw:
        return None
    try:
        parsed: object = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return _as_str_dict(parsed)


def _row_str(row: sqlite3.Row, col: str, fallback: str = "") -> str:
    if col not in row.keys():
        return fallback
    val: object = row[col]
    return str(val) if isinstance(val, str) and val else fallback


def _merge_passive_nodes(mem: dict[str, object], passive_nodes: Sequence[str] | None) -> bool:
    if not passive_nodes:
        return False
    raw_existing: object = mem.get("passive_nodes")
    existing_nodes = [str(n) for n in raw_existing] if _is_obj_list(raw_existing) else []
    existing_lower = {n.lower() for n in existing_nodes}
    changed = False
    for node in passive_nodes:
        if node.lower() not in existing_lower:
            existing_nodes.append(node)
            existing_lower.add(node.lower())
            changed = True
    mem["passive_nodes"] = existing_nodes[:30]
    return changed


def _item_key_label(item: Mapping[str, object]) -> str:
    raw_name: object = item.get("name") or item.get("base_type") or "Item"
    return str(raw_name).strip() or "Item"


def _compact_parsed_item(item: Mapping[str, object], label: str) -> dict[str, object]:
    raw_mods: object = item.get("mods")
    mods = list(raw_mods)[:8] if _is_obj_list(raw_mods) else []
    return {
        "name": label,
        "item_class": item.get("item_class"),
        "rarity": item.get("rarity"),
        "base_type": item.get("base_type"),
        "dps": item.get("dps"),
        "resistances": item.get("resistances"),
        "highlights": item.get("highlights"),
        "mods": mods,
    }


def _existing_equipped_items(mem: dict[str, object]) -> tuple[list[dict[str, object]], dict[str, int]]:
    raw_existing: object = mem.get("equipped_items")
    raw_list = raw_existing if _is_obj_list(raw_existing) else []
    existing_items = [d for entry in raw_list if (d := _as_str_dict(entry)) is not None]
    by_name = {
        str(it.get("name") or it.get("base_type") or "").lower(): idx
        for idx, it in enumerate(existing_items)
    }
    return existing_items, by_name


def _merge_equipped_items(
    mem: dict[str, object],
    parsed_items: Sequence[Mapping[str, object]] | None,
) -> bool:
    if not parsed_items:
        return False
    existing_items, by_name = _existing_equipped_items(mem)
    for item in parsed_items:
        label = _item_key_label(item)
        compact = _compact_parsed_item(item, label)
        key = label.lower()
        if key in by_name:
            existing_items[by_name[key]] = compact
        else:
            existing_items.append(compact)
            by_name[key] = len(existing_items) - 1
    mem["equipped_items"] = existing_items[:15]
    return True


def _auto_title_if_default(current_title: str, user_text: str | None) -> str | None:
    if current_title not in _DEFAULT_SESSION_TITLES or not user_text:
        return None
    clean_title = _title_from_text(user_text)
    return clean_title or None


def _ensure_columns(conn: sqlite3.Connection, table: str, definitions: Sequence[tuple[str, str]]) -> None:
    rows: list[sqlite3.Row] = conn.execute(f"PRAGMA table_info({table})").fetchall()
    existing = {str(r["name"]) for r in rows}
    for col_name, col_ddl in definitions:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_ddl}")


class SessionStore:
    """SQLite store for persistent personal PoE 2 build environments, sessions, and character memory."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    env_key TEXT NOT NULL DEFAULT 'general',
                    env_title TEXT NOT NULL DEFAULT 'General',
                    loaded_build_json TEXT NOT NULL DEFAULT '',
                    character_memory TEXT NOT NULL,
                    agy_conversation_id TEXT NOT NULL DEFAULT '',
                    agy_context_hash TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            _ensure_columns(
                conn,
                "sessions",
                (
                    ("env_key", "TEXT NOT NULL DEFAULT 'general'"),
                    ("env_title", "TEXT NOT NULL DEFAULT 'General'"),
                    ("loaded_build_json", "TEXT NOT NULL DEFAULT ''"),
                    ("agy_conversation_id", "TEXT NOT NULL DEFAULT ''"),
                    ("agy_context_hash", "TEXT NOT NULL DEFAULT ''"),
                ),
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
                """
            )
            _ensure_columns(
                conn,
                "messages",
                (
                    ("comparisons_json", "TEXT NOT NULL DEFAULT '[]'"),
                    ("statuses_json", "TEXT NOT NULL DEFAULT '[]'"),
                    ("passive_plan_json", "TEXT NOT NULL DEFAULT ''"),
                ),
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at)")
            conn.execute("CREATE TABLE IF NOT EXISTS build_guides (owner TEXT PRIMARY KEY, guide_json TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS squire_inventories (owner TEXT PRIMARY KEY, gear_json TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS item_ratings (key TEXT PRIMARY KEY, ratings_json TEXT NOT NULL)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cli_requests "
                "(created_at REAL NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL)"
            )

    def record_cli_request(self, provider: str, model: str) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute("DELETE FROM cli_requests WHERE created_at < ?", (now - CLI_USAGE_WINDOW_S,))
            conn.execute("INSERT INTO cli_requests VALUES (?, ?, ?)", (now, provider, model))

    def cli_request_counts(self) -> list[dict[str, object]]:
        """Answered requests per CLI and model, today (local time) and in the last 7 days."""
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._connect() as conn:
            rows: list[sqlite3.Row] = conn.execute(
                "SELECT provider, model, SUM(created_at >= ?) AS today, COUNT(*) AS week "
                "FROM cli_requests WHERE created_at >= ? "
                "GROUP BY provider, model ORDER BY week DESC, provider, model",
                (today, time.time() - CLI_USAGE_WINDOW_S),
            ).fetchall()
        return [{str(k): row[k] for k in row.keys()} for row in rows]

    def clear_cli_requests(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM cli_requests")

    def _row_to_session(
        self,
        row: sqlite3.Row,
        *,
        include_build: bool = False,
        messages: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        parsed_mem = _parse_json_dict_or_empty(str(row["character_memory"]))
        merged_mem: dict[str, object] = {**default_character_memory(), **parsed_mem}
        raw_build = _row_str(row, "loaded_build_json")

        out: dict[str, object] = {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "env_key": _row_str(row, "env_key", "general"),
            "env_title": _row_str(row, "env_title", "General"),
            "has_build": bool(raw_build),
            "character_memory": merged_mem,
            "agy_conversation_id": _row_str(row, "agy_conversation_id"),
            "agy_context_hash": _row_str(row, "agy_context_hash"),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }
        if include_build:
            out["loaded_build"] = _load_build(raw_build) if raw_build else None
        if messages is not None:
            out["messages"] = messages
        return out

    def list_sessions(self) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows: list[sqlite3.Row] = conn.execute("SELECT * FROM sessions ORDER BY updated_at DESC").fetchall()
        return [self._row_to_session(r, include_build=False) for r in rows]

    def get_latest_build_for_env(self, env_key: str) -> dict[str, object] | None:
        if not env_key or env_key == "general":
            return None
        with self._connect() as conn:
            row: sqlite3.Row | None = conn.execute(
                "SELECT loaded_build_json FROM sessions WHERE env_key = ? AND loaded_build_json != '' ORDER BY updated_at DESC LIMIT 1",
                (env_key,),
            ).fetchone()
        if row is None or not row["loaded_build_json"]:
            return None
        return _load_build(str(row["loaded_build_json"]))

    def _resolve_initial_build(
        self,
        env_key: str,
        loaded_build: Mapping[str, object] | None,
    ) -> Mapping[str, object] | None:
        if loaded_build is not None:
            return loaded_build
        if env_key and env_key != "general":
            return self.get_latest_build_for_env(env_key)
        return None

    def create_session(
        self,
        title: str = "New Build Session",
        *,
        character_memory: Mapping[str, object] | None = None,
        env_key: str = "general",
        env_title: str = "General",
        loaded_build: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        now = time.time()
        sid = str(uuid.uuid4())
        mem: dict[str, object] = {**default_character_memory(), **(dict(character_memory) if character_memory else {})}
        resolved_build = self._resolve_initial_build(env_key, loaded_build)
        build_json = json.dumps(dict(resolved_build), ensure_ascii=False) if resolved_build else ""

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions
                  (id, title, env_key, env_title, loaded_build_json, character_memory, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    title.strip() or "New Build Session",
                    env_key or "general",
                    env_title or "General",
                    build_json,
                    json.dumps(mem, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        created = self.get_session(sid, include_messages=True, include_build=True)
        if created is None:
            raise RuntimeError(f"Failed to load newly created session {sid}")
        return created

    def get_session(
        self,
        session_id: str,
        include_messages: bool = True,
        include_build: bool = True,
    ) -> dict[str, object] | None:
        with self._connect() as conn:
            row: sqlite3.Row | None = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            return None
        messages = self.get_messages(session_id) if include_messages else None
        return self._row_to_session(row, include_build=include_build, messages=messages)

    @staticmethod
    def _resolve_updated_memory_and_build(
        existing: Mapping[str, object],
        character_memory: Mapping[str, object] | None,
        loaded_build: Mapping[str, object] | None,
    ) -> tuple[dict[str, object], str]:
        existing_mem = _as_str_dict(existing.get("character_memory")) or default_character_memory()
        new_mem: dict[str, object] = (
            {**default_character_memory(), **dict(character_memory)}
            if character_memory is not None
            else existing_mem
        )
        new_build = dict(loaded_build) if loaded_build is not None else _as_str_dict(existing.get("loaded_build"))
        build_json = json.dumps(new_build, ensure_ascii=False) if new_build else ""
        return new_mem, build_json

    @classmethod
    def _merged_update_values(
        cls,
        existing: Mapping[str, object],
        title: str | None,
        *,
        character_memory: Mapping[str, object] | None,
        env_key: str | None,
        env_title: str | None,
        loaded_build: Mapping[str, object] | None,
    ) -> tuple[str, dict[str, object], str, str, str]:
        clean_title = title.strip() if title is not None else ""
        new_title = clean_title or str(existing["title"])
        new_mem, build_json = cls._resolve_updated_memory_and_build(existing, character_memory, loaded_build)
        new_env_key = env_key if env_key is not None else str(existing["env_key"])
        new_env_title = env_title if env_title is not None else str(existing["env_title"])
        return new_title, new_mem, new_env_key, new_env_title, build_json

    def update_session(
        self,
        session_id: str,
        title: str | None = None,
        *,
        character_memory: Mapping[str, object] | None = None,
        env_key: str | None = None,
        env_title: str | None = None,
        loaded_build: Mapping[str, object] | None = None,
    ) -> dict[str, object] | None:
        existing = self.get_session(session_id, include_messages=False, include_build=True)
        if existing is None:
            return None

        new_title, new_mem, new_env_key, new_env_title, build_json = self._merged_update_values(
            existing,
            title,
            character_memory=character_memory,
            env_key=env_key,
            env_title=env_title,
            loaded_build=loaded_build,
        )
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE sessions
                SET title = ?, env_key = ?, env_title = ?, loaded_build_json = ?, character_memory = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_title,
                    new_env_key,
                    new_env_title,
                    build_json,
                    json.dumps(new_mem, ensure_ascii=False),
                    time.time(),
                    session_id,
                ),
            )
        return self.get_session(session_id, include_messages=True, include_build=True)

    def delete_session(self, session_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            conn.execute(
                "DELETE FROM build_guides WHERE owner = ? OR owner LIKE 'env:%' "
                "AND substr(owner, 5) NOT IN (SELECT env_key FROM sessions)",
                (f"session:{session_id}",),
            )
            conn.execute(
                "DELETE FROM squire_inventories WHERE owner = ? OR owner LIKE 'env:%' "
                "AND substr(owner, 5) NOT IN (SELECT env_key FROM sessions)",
                (f"session:{session_id}",),
            )
        return cur.rowcount > 0

    @staticmethod
    def _guide_owner(session: Mapping[str, object]) -> str:
        """Every chat of a build environment shares its guide; General chats have nothing in common."""
        env = str(session.get("env_key") or "general")
        return f"session:{session['id']}" if env == "general" else f"env:{env}"

    def get_guide(self, session: Mapping[str, object]) -> dict[str, object] | None:
        with self._connect() as conn:
            row: sqlite3.Row | None = conn.execute(
                "SELECT guide_json FROM build_guides WHERE owner = ?", (self._guide_owner(session),)
            ).fetchone()
        return _parse_optional_json_dict(str(row["guide_json"])) if row is not None else None

    def set_guide(self, session: Mapping[str, object], guide: Mapping[str, object] | None) -> None:
        owner = self._guide_owner(session)
        with self._connect() as conn:
            if guide is None:
                conn.execute("DELETE FROM build_guides WHERE owner = ?", (owner,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO build_guides (owner, guide_json) VALUES (?, ?)",
                    (owner, json.dumps(dict(guide), ensure_ascii=False)),
                )

    def get_item_ratings(self, key: str) -> dict[str, object] | None:
        with self._connect() as conn:
            row: sqlite3.Row | None = conn.execute("SELECT ratings_json FROM item_ratings WHERE key = ?", (key,)).fetchone()
        return _parse_optional_json_dict(str(row["ratings_json"])) if row is not None else None

    def save_item_ratings(self, key: str, ratings: Mapping[str, object]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO item_ratings VALUES (?, ?)",
                (key, json.dumps(dict(ratings), ensure_ascii=False)),
            )
            conn.execute(
                "DELETE FROM item_ratings WHERE rowid NOT IN "
                "(SELECT rowid FROM item_ratings ORDER BY rowid DESC LIMIT ?)",
                (MAX_SAVED_RATINGS,),
            )

    def get_squire_gear(self, session: Mapping[str, object]) -> dict[str, dict[str, object]]:
        with self._connect() as conn:
            row: sqlite3.Row | None = conn.execute(
                "SELECT gear_json FROM squire_inventories WHERE owner = ?", (self._guide_owner(session),)
            ).fetchone()
        if row is None:
            return {}
        raw_dict = _parse_json_dict_or_empty(str(row["gear_json"]))
        return {k: sub for k, v in raw_dict.items() if (sub := _as_str_dict(v)) is not None}

    def set_squire_gear(self, session: Mapping[str, object], gear: Mapping[str, object] | None) -> None:
        owner = self._guide_owner(session)
        with self._connect() as conn:
            if not gear:
                conn.execute("DELETE FROM squire_inventories WHERE owner = ?", (owner,))
            else:
                serializable = {k: (dict(v) if _is_obj_dict(v) else v) for k, v in gear.items() if v is not None}
                conn.execute(
                    "INSERT OR REPLACE INTO squire_inventories (owner, gear_json) VALUES (?, ?)",
                    (owner, json.dumps(serializable, ensure_ascii=False)),
                )

    def set_agy_state(
        self,
        session_id: str,
        conversation_id: str,
        context_hash: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET agy_conversation_id = ?, agy_context_hash = ? WHERE id = ?",
                (conversation_id or "", context_hash or "", session_id),
            )

    def clear_agy_state(self, session_id: str) -> None:
        self.set_agy_state(session_id, "", "")

    def get_messages(self, session_id: str) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows: list[sqlite3.Row] = conn.execute(
                "SELECT id, role, content, sources_json, comparisons_json, statuses_json, passive_plan_json, created_at FROM messages WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
        return [
            {
                "id": str(r["id"]),
                "role": str(r["role"]),
                "content": str(r["content"]),
                "sources": _parse_json_list(str(r["sources_json"])),
                "comparisons": _parse_json_list(str(r["comparisons_json"])),
                "passive_plan": _parse_optional_json_dict(str(r["passive_plan_json"] or "")),
                "statuses": _parse_json_list(str(r["statuses_json"])),
                "created_at": float(r["created_at"]),
            }
            for r in rows
        ]

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        sources: Sequence[Mapping[str, str]] | None = None,
        comparisons: Sequence[Mapping[str, object]] | None = None,
        statuses: Sequence[str] | None = None,
        passive_plan: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        now = time.time()
        mid = str(uuid.uuid4())
        sources_list = [dict(s) for s in sources] if sources else []
        comp_list = [dict(c) for c in comparisons] if comparisons else []
        status_list = list(statuses) if statuses else []
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO messages (id, session_id, role, content, sources_json, comparisons_json, statuses_json, passive_plan_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mid,
                    session_id,
                    role,
                    content,
                    json.dumps(sources_list, ensure_ascii=False),
                    json.dumps(comp_list, ensure_ascii=False),
                    json.dumps(status_list, ensure_ascii=False),
                    json.dumps(dict(passive_plan), ensure_ascii=False) if passive_plan else "",
                    now,
                ),
            )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        return {
            "id": mid,
            "role": role,
            "content": content,
            "sources": sources_list,
            "created_at": now,
        }

    @staticmethod
    def _set_if_blank(mem: dict[str, object], key: str, value: str | None) -> bool:
        if not value or mem.get(key):
            return False
        mem[key] = value
        return True

    def merge_auto_memory(
        self,
        session_id: str,
        *,
        class_name: str | None = None,
        ascendancy: str | None = None,
        passive_nodes: Sequence[str] | None = None,
        parsed_items: Sequence[Mapping[str, object]] | None = None,
        user_text_for_title: str | None = None,
    ) -> dict[str, object] | None:
        session = self.get_session(session_id, include_messages=False, include_build=False)
        if session is None:
            return None

        mem = _as_str_dict(session.get("character_memory")) or default_character_memory()
        updates = (
            self._set_if_blank(mem, "class_name", class_name),
            self._set_if_blank(mem, "ascendancy", ascendancy),
            _merge_passive_nodes(mem, passive_nodes),
            _merge_equipped_items(mem, parsed_items),
        )
        new_title = _auto_title_if_default(str(session["title"]), user_text_for_title)
        if any(updates) or new_title is not None:
            return self.update_session(session_id, title=new_title, character_memory=mem)
        return session


session_store = SessionStore()
