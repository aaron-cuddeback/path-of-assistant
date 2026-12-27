import re
from pathlib import Path

from app.mobalytics_parser import SLOT_LABELS
from app.passive_tree import get_passive_tree

CHAT_UI = Path(__file__).resolve().parents[2] / "frontend/src/components/_ChatInterfacePane.tsx"


def test_slot_labels_are_english():
    assert SLOT_LABELS["leftRing"] == "Left Ring"
    assert all(label.isascii() for label in SLOT_LABELS.values())


def test_suggested_passive_exists_in_tree():
    """The starter prompt must point at a node the bundled tree actually has."""
    match = re.search(r'node: locName\("([^"]+)"\)', CHAT_UI.read_text(encoding="utf-8"))
    assert match
    assert match.group(1).lower() in get_passive_tree()._name_to_ids
