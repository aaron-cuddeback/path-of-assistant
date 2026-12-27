"""Passive respec for the chat agent, the command line and MCP clients.

With a session id the running app calculates it, so the chat can show the result on the passive tree.
With a stored build id it is calculated in this process.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from app import pob_parser
from app.passive_respec import passive_respec
from app.pob_details import BUILD_ID_RE
from app.pob_engine import pob_engine
from app.tools.equip_compared import post_to_app


def respec_for_session(session_id: str, options: dict[str, Any], api_base: str | None = None) -> dict[str, Any]:
    body = {"session_id": session_id.strip(), "from_chat": True, **options}
    return post_to_app("/api/passive-respec", body, api_base, "Nothing was calculated")


def stored_build_xml(build: str) -> str | dict[str, Any]:
    """The XML of a stored build, or the answer that says why there is none.

    ``build`` is the ``pob_xml_path`` of an imported build or just its 40- or 64-character hex file name.
    """
    build_id = PurePosixPath(build.strip().replace("\\", "/")).stem.lower()
    if not BUILD_ID_RE.match(build_id):
        return {"ok": False, "error": "unknown_build", "message": "That is not the id of a stored PoB2 build."}
    try:
        return (pob_parser.BUILD_XML_CACHE_DIR / f"{build_id}.xml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"ok": False, "error": "unknown_build", "message": "That PoB2 build is not stored here. Import it first."}


def respec_for_build(build: str, options: dict[str, Any]) -> dict[str, Any]:
    xml_text = stored_build_xml(build)
    if isinstance(xml_text, dict):
        return xml_text
    try:
        return passive_respec(xml_text, pob_engine, **options)
    finally:
        pob_engine.shutdown()
