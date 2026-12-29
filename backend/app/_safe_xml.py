"""Pure-stdlib fail-closed XML parser rejecting DTDs, entities, and oversized inputs."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from xml.parsers import expat

MAX_POB_XML_BYTES = 20 * 1024 * 1024


def _reject_xml_construct(*_args: object) -> None:
    raise ValueError("XML DTD, entity, and external references are forbidden.")


def _reject_external_entity(*_args: object) -> int:
    return 0


def parse_xml_safe(xml_text: str, *, max_bytes: int = MAX_POB_XML_BYTES) -> ET.Element:
    """Parse XML after rejecting DTDs, entity declarations, and oversized payloads."""
    raw = xml_text.encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError("XML payload exceeds maximum allowed size.")
    guard = expat.ParserCreate()
    guard.StartDoctypeDeclHandler = _reject_xml_construct
    guard.EntityDeclHandler = _reject_xml_construct
    guard.UnparsedEntityDeclHandler = _reject_xml_construct
    guard.NotationDeclHandler = _reject_xml_construct
    guard.ExternalEntityRefHandler = _reject_external_entity
    try:
        guard.Parse(raw, True)
    except expat.ExpatError as exc:
        raise ET.ParseError(str(exc)) from exc
    return ET.fromstring(xml_text)
