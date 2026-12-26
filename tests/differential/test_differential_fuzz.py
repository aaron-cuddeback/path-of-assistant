"""Hypothesis differential and boundary fuzz tests comparing HEAD against upstream v1.10.3 (6aa0c27)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

REPO = Path(__file__).resolve().parents[2]
BASELINE_COMMIT = "6aa0c2760754865443f6251ec091c2ac1504c16d"


def _eval_parsers_in_backend(backend_dir: Path, items: list[str], xmls: list[str]) -> dict:
    script = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from app.item_parser import parse_single_item
from app.pob_parser import parse_pob_xml

payload = json.loads(sys.stdin.read())
out_items = [parse_single_item(t) for t in payload["items"]]
out_xmls = [parse_pob_xml(x) for x in payload["xmls"]]
print(json.dumps({"items": out_items, "xmls": out_xmls}, sort_keys=True, default=str))
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(backend_dir),
        input=json.dumps({"items": items, "xmls": xmls}),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(proc.stdout)


def test_differential_item_and_pob_xml_batch() -> None:
    """Compare upstream v1.10.3 (6aa0c27) and HEAD across 80 generated items and 40 PoB2 XMLs."""
    items: list[str] = []
    xmls: list[str] = []

    @settings(max_examples=80, deadline=None, database=None)
    @given(
        low=st.integers(min_value=1, max_value=500),
        delta=st.integers(min_value=0, max_value=500),
        aps=st.floats(min_value=0.5, max_value=4.0, allow_nan=False, allow_infinity=False),
        qual=st.integers(min_value=0, max_value=30),
        rarity=st.sampled_from(["Normal", "Magic", "Rare", "Unique"]),
        extra=st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40),
    )
    def gen_item(low: int, delta: int, aps: float, qual: int, rarity: str, extra: str) -> None:
        items.append(
            f"Item Class: Bows\nRarity: {rarity}\nFuzz Bow\nDualstring Bow\n--------\n"
            f"Quality: +{qual}% (augmented)\nPhysical Damage: {low}-{low + delta} (augmented)\n"
            f"Critical Strike Chance: 5.00%\nAttacks per Second: {aps:.2f}\n--------\n{extra}\n"
        )

    @settings(max_examples=40, deadline=None, database=None)
    @given(
        level=st.integers(min_value=1, max_value=100),
        cls=st.sampled_from(["Ranger", "Witch", "Sorceress", "Warrior", "Mercenary", "Monk"]),
        noise=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-", max_size=30),
    )
    def gen_xml(level: int, cls: str, noise: str) -> None:
        xmls.append(
            f'<PathOfBuilding2><Build level="{level}" className="{cls}" ascendClassName="{noise}"/>'
            f'<Tree activeSpec="1"><Spec treeVersion="0_1" classId="4" nodes="50459"/></Tree>'
            f'<Skills/><Items/></PathOfBuilding2>'
        )

    gen_item()
    gen_xml()
    assert len(items) == 80 and len(xmls) == 40

    with tempfile.TemporaryDirectory(prefix="poa_diff_wt_") as td:
        wt = Path(td) / "base"
        subprocess.run(
            ["git", "-C", str(REPO), "worktree", "add", "--detach", str(wt), BASELINE_COMMIT],
            check=True,
            capture_output=True,
        )
        try:
            base_out = _eval_parsers_in_backend(wt / "backend", items, xmls)
            head_out = _eval_parsers_in_backend(REPO / "backend", items, xmls)
            assert head_out == base_out
        finally:
            subprocess.run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)], capture_output=True)


@settings(max_examples=80, deadline=None)
@given(host=st.text(max_size=40), port=st.integers(min_value=1, max_value=65535))
def test_urlsplit_boundary_invariants(host: str, port: int) -> None:
    url = f"http://{host}:{port}"
    try:
        parsed = urlsplit(url)
    except ValueError:
        return
    if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        assert parsed.port == port or parsed.port is None
