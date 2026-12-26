from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "sessions.db"
CLI_USAGE_WINDOW_S = 7 * 24 * 3600
MAX_SAVED_RATINGS = 50


def default_character_memory() -> dict[str, Any]:
    return {
        "class_name": "",
        "ascendancy": "",
        "level_or_stage": "",
        "main_skills": [],
        "equipped_items": [],
        "passive_nodes": [],
        "notes": "",
    }


TITLE_MAX_CHARS = 46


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


def _load_build(raw: str) -> dict[str, Any]:
    """A stored build. Older imports could store Infinity (immune builds), which no response can carry."""
    return json.loads(raw, parse_constant=lambda _: None)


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
            # Safe schema migration for existing local sessions.db files
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
            if "env_key" not in cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN env_key TEXT NOT NULL DEFAULT 'general'")
            if "env_title" not in cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN env_title TEXT NOT NULL DEFAULT 'General'")
            if "loaded_build_json" not in cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN loaded_build_json TEXT NOT NULL DEFAULT ''")
            if "agy_conversation_id" not in cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN agy_conversation_id TEXT NOT NULL DEFAULT ''")
            if "agy_context_hash" not in cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN agy_context_hash TEXT NOT NULL DEFAULT ''")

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
            # Item comparison cards shown with an answer
            message_cols = {row["name"] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
            if "comparisons_json" not in message_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN comparisons_json TEXT NOT NULL DEFAULT '[]'")
            # The thinking steps shown above an answer
            if "statuses_json" not in message_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN statuses_json TEXT NOT NULL DEFAULT '[]'")
            # The passive respec shown with an answer
            if "passive_plan_json" not in message_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN passive_plan_json TEXT NOT NULL DEFAULT ''")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at)"
            )
            # The build guide file added to an environment (or to one General session)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS build_guides (owner TEXT PRIMARY KEY, guide_json TEXT NOT NULL)"
            )
            # Squire companion gear saved per environment (or per General session)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS squire_inventories (owner TEXT PRIMARY KEY, gear_json TEXT NOT NULL)"
            )
            # Item ratings of the last builds, by a hash of everything they depend on
            conn.execute(
                "CREATE TABLE IF NOT EXISTS item_ratings "
                "(key TEXT PRIMARY KEY, ratings_json TEXT NOT NULL)"
            )
            # One row per answered AI request. No token counts: the CLIs report them in ways that
            # cannot be added up (agy per conversation, some without cached input, some not at all).
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cli_requests "
                "(created_at REAL NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL)"
            )

    def record_cli_request(self, provider: str, model: str) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute("DELETE FROM cli_requests WHERE created_at < ?", (now - CLI_USAGE_WINDOW_S,))
            conn.execute("INSERT INTO cli_requests VALUES (?, ?, ?)", (now, provider, model))

    def cli_request_counts(self) -> list[dict[str, Any]]:
        """Answered requests per CLI and model, today (local time) and in the last 7 days."""
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT provider, model, SUM(created_at >= ?) AS today, COUNT(*) AS week "
                "FROM cli_requests WHERE created_at >= ? "
                "GROUP BY provider, model ORDER BY week DESC, provider, model",
                (today, time.time() - CLI_USAGE_WINDOW_S),
            ).fetchall()
        return [dict(row) for row in rows]

    def clear_cli_requests(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM cli_requests")

    def _row_to_session(
        self,
        row: sqlite3.Row,
        include_messages: bool = False,
        include_build: bool = False,
    ) -> dict[str, Any]:
        try:
            mem = json.loads(row["character_memory"])
        except Exception:
            mem = default_character_memory()
        merged_mem = {**default_character_memory(), **mem}

        raw_build = row["loaded_build_json"] if "loaded_build_json" in row.keys() else ""
        has_build = bool(raw_build)

        out: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "env_key": row["env_key"] or "general",
            "env_title": row["env_title"] or "General",
            "has_build": has_build,
            "character_memory": merged_mem,
            "agy_conversation_id": (
                row["agy_conversation_id"] if "agy_conversation_id" in row.keys() else ""
            ) or "",
            "agy_context_hash": (
                row["agy_context_hash"] if "agy_context_hash" in row.keys() else ""
            ) or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_build and raw_build:
            try:
                out["loaded_build"] = _load_build(raw_build)
            except Exception:
                out["loaded_build"] = None
        elif include_build:
            out["loaded_build"] = None

        if include_messages:
            out["messages"] = self.get_messages(row["id"])
        return out

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC"
            ).fetchall()
        return [
            self._row_to_session(r, include_messages=False, include_build=False)
            for r in rows
        ]

    def get_latest_build_for_env(self, env_key: str) -> dict[str, Any] | None:
        if not env_key or env_key == "general":
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT loaded_build_json FROM sessions WHERE env_key = ? AND loaded_build_json != '' ORDER BY updated_at DESC LIMIT 1",
                (env_key,),
            ).fetchone()
        if not row or not row["loaded_build_json"]:
            return None
        try:
            return _load_build(row["loaded_build_json"])
        except Exception:
            return None

    def create_session(
        self,
        title: str = "New Build Session",
        character_memory: dict[str, Any] | None = None,
        env_key: str = "general",
        env_title: str = "General",
        loaded_build: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        sid = str(uuid.uuid4())
        mem = {**default_character_memory(), **(character_memory or {})}

        # If creating a new session under an existing build environment, inherit its parsed build!
        if loaded_build is None and env_key and env_key != "general":
            loaded_build = self.get_latest_build_for_env(env_key)

        build_json = json.dumps(loaded_build, ensure_ascii=False) if loaded_build else ""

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
        return self.get_session(sid, include_messages=True, include_build=True)  # type: ignore[return-value]

    def get_session(
        self,
        session_id: str,
        include_messages: bool = True,
        include_build: bool = True,
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            return None
        return self._row_to_session(
            row, include_messages=include_messages, include_build=include_build
        )

    def update_session(
        self,
        session_id: str,
        title: str | None = None,
        character_memory: dict[str, Any] | None = None,
        env_key: str | None = None,
        env_title: str | None = None,
        loaded_build: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get_session(session_id, include_messages=False, include_build=True)
        if not existing:
            return None

        new_title = title.strip() if title is not None and title.strip() else existing["title"]
        new_mem = (
            {**default_character_memory(), **character_memory}
            if character_memory is not None
            else existing["character_memory"]
        )
        new_env_key = env_key if env_key is not None else existing["env_key"]
        new_env_title = env_title if env_title is not None else existing["env_title"]
        new_build = loaded_build if loaded_build is not None else existing.get("loaded_build")
        build_json = json.dumps(new_build, ensure_ascii=False) if new_build else ""

        now = time.time()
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
                    now,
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
    def _guide_owner(session: dict[str, Any]) -> str:
        """Every chat of a build environment shares its guide; General chats have nothing in common."""
        env = session.get("env_key") or "general"
        return f"session:{session['id']}" if env == "general" else f"env:{env}"

    def get_guide(self, session: dict[str, Any]) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT guide_json FROM build_guides WHERE owner = ?", (self._guide_owner(session),)
            ).fetchone()
        return json.loads(row["guide_json"]) if row else None

    def set_guide(self, session: dict[str, Any], guide: dict[str, Any] | None) -> None:
        owner = self._guide_owner(session)
        with self._connect() as conn:
            if guide is None:
                conn.execute("DELETE FROM build_guides WHERE owner = ?", (owner,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO build_guides (owner, guide_json) VALUES (?, ?)",
                    (owner, json.dumps(guide, ensure_ascii=False)),
                )

    def get_item_ratings(self, key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT ratings_json FROM item_ratings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["ratings_json"]) if row else None

    def save_item_ratings(self, key: str, ratings: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO item_ratings VALUES (?, ?)",
                (key, json.dumps(ratings, ensure_ascii=False)),
            )
            # A replaced row gets a new rowid, so the highest ones are the newest
            conn.execute(
                "DELETE FROM item_ratings WHERE rowid NOT IN "
                "(SELECT rowid FROM item_ratings ORDER BY rowid DESC LIMIT ?)",
                (MAX_SAVED_RATINGS,),
            )

    def get_squire_gear(self, session: dict[str, Any]) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT gear_json FROM squire_inventories WHERE owner = ?", (self._guide_owner(session),)
            ).fetchone()
        if not row:
            return {}
        try:
            data = json.loads(row["gear_json"])
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def set_squire_gear(self, session: dict[str, Any], gear: dict[str, dict[str, Any]] | None) -> None:
        owner = self._guide_owner(session)
        with self._connect() as conn:
            if not gear:
                conn.execute("DELETE FROM squire_inventories WHERE owner = ?", (owner,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO squire_inventories (owner, gear_json) VALUES (?, ?)",
                    (owner, json.dumps(gear, ensure_ascii=False)),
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

    def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, content, sources_json, comparisons_json, statuses_json, passive_plan_json, created_at FROM messages WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
        msgs = []
        for r in rows:
            try:
                sources = json.loads(r["sources_json"])
            except Exception:
                sources = []
            try:
                comparisons = json.loads(r["comparisons_json"])
            except Exception:
                comparisons = []
            try:
                statuses = json.loads(r["statuses_json"])
            except Exception:
                statuses = []
            try:
                passive_plan = json.loads(r["passive_plan_json"] or "null")
            except Exception:
                passive_plan = None
            msgs.append(
                {
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "sources": sources,
                    "comparisons": comparisons,
                    "passive_plan": passive_plan,
                    "statuses": statuses,
                    "created_at": r["created_at"],
                }
            )
        return msgs

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        sources: list[dict[str, str]] | None = None,
        comparisons: list[dict[str, Any]] | None = None,
        statuses: list[str] | None = None,
        passive_plan: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        mid = str(uuid.uuid4())
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO messages (id, session_id, role, content, sources_json, comparisons_json, statuses_json, passive_plan_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mid, session_id, role, content,
                    json.dumps(sources or [], ensure_ascii=False),
                    json.dumps(comparisons or [], ensure_ascii=False),
                    json.dumps(statuses or [], ensure_ascii=False),
                    json.dumps(passive_plan, ensure_ascii=False) if passive_plan else "",
                    now,
                ),
            )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        return {
            "id": mid,
            "role": role,
            "content": content,
            "sources": sources or [],
            "created_at": now,
        }

    def merge_auto_memory(
        self,
        session_id: str,
        *,
        class_name: str | None = None,
        ascendancy: str | None = None,
        passive_nodes: list[str] | None = None,
        parsed_items: list[dict[str, Any]] | None = None,
        user_text_for_title: str | None = None,
    ) -> dict[str, Any] | None:
        session = self.get_session(session_id, include_messages=False, include_build=False)
        if not session:
            return None

        mem = dict(session["character_memory"])
        changed = False

        if class_name and not mem.get("class_name"):
            mem["class_name"] = class_name
            changed = True
        if ascendancy and not mem.get("ascendancy"):
            mem["ascendancy"] = ascendancy
            changed = True

        if passive_nodes:
            existing_nodes = list(mem.get("passive_nodes") or [])
            existing_lower = {n.lower() for n in existing_nodes}
            for node in passive_nodes:
                if node.lower() not in existing_lower:
                    existing_nodes.append(node)
                    existing_lower.add(node.lower())
                    changed = True
            mem["passive_nodes"] = existing_nodes[:30]

        if parsed_items:
            existing_items = list(mem.get("equipped_items") or [])
            by_name = {
                (it.get("name") or it.get("base_type") or "").lower(): idx
                for idx, it in enumerate(existing_items)
                if isinstance(it, dict)
            }
            for item in parsed_items:
                label = (item.get("name") or item.get("base_type") or "Item").strip()
                compact = {
                    "name": label,
                    "item_class": item.get("item_class"),
                    "rarity": item.get("rarity"),
                    "base_type": item.get("base_type"),
                    "dps": item.get("dps"),
                    "resistances": item.get("resistances"),
                    "highlights": item.get("highlights"),
                    "mods": (item.get("mods") or [])[:8],
                }
                key = label.lower()
                if key in by_name:
                    existing_items[by_name[key]] = compact
                else:
                    existing_items.append(compact)
                    by_name[key] = len(existing_items) - 1
                changed = True
            mem["equipped_items"] = existing_items[:15]

        new_title = None
        if session["title"] in {"New Build Session", "Yeni Build Oturumu"} and user_text_for_title:
            clean_title = _title_from_text(user_text_for_title)
            if clean_title:
                new_title = clean_title
                changed = True

        if changed:
            return self.update_session(session_id, title=new_title, character_memory=mem)
        return session


session_store = SessionStore()
