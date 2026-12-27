"""Download PoE 2 weapon base stats from PathOfBuilding-PoE2 and write data/weapon_bases.json.

The overlay uses these to work out the weapon DPS of gear imported from PoB2, whose
item text carries only the base type and mods, not the damage lines.

Usage:
    python scripts/update_weapon_bases.py            # from GitHub (PathOfBuilding-PoE2 dev)
    python scripts/update_weapon_bases.py <Bases>    # from a local PoB2 "Data/Bases" folder
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import httpx

RAW_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/dev/"
    "src/Data/Bases/{name}.lua"
)
WEAPON_FILES = (
    "axe", "bow", "claw", "crossbow", "dagger", "flail", "mace",
    "sceptre", "spear", "staff", "sword", "talisman", "traptool", "wand",
)
OUT_PATH = Path(__file__).resolve().parent.parent / "data" / "weapon_bases.json"

_BLOCK_RE = re.compile(r'itemBases\["[^"]+"\]\s*=\s*\{(.*?)\n\}', re.DOTALL)
_NAME_RE = re.compile(r'^\s*name\s*=\s*"([^"]+)"', re.MULTILINE)
_TYPE_RE = re.compile(r'^\s*type\s*=\s*"([^"]+)"', re.MULTILINE)
_SUBTYPE_RE = re.compile(r'^\s*subType\s*=\s*"([^"]+)"', re.MULTILINE)
_WEAPON_RE = re.compile(r"^\s*weapon\s*=\s*\{([^}]*)\}", re.MULTILINE)
_FIELD_RE = re.compile(r"(\w+)\s*=\s*([\d.]+)")

# PoB2 weapon field -> our key
_FIELDS = {
    "PhysicalMin": "physical_min",
    "PhysicalMax": "physical_max",
    "FireMin": "fire_min",
    "FireMax": "fire_max",
    "ColdMin": "cold_min",
    "ColdMax": "cold_max",
    "LightningMin": "lightning_min",
    "LightningMax": "lightning_max",
    "ChaosMin": "chaos_min",
    "ChaosMax": "chaos_max",
    "CritChanceBase": "crit_chance",
    "AttackRateBase": "attacks_per_second",
}

type WeaponEntry = dict[str, str | int | float]


def _parse_weapon_fields(weapon_body: str) -> WeaponEntry:
    fields: WeaponEntry = {}
    for key, raw in _FIELD_RE.findall(weapon_body):
        mapped = _FIELDS.get(key)
        if mapped is not None:
            num = float(raw)
            fields[mapped] = int(num) if num.is_integer() and key != "AttackRateBase" else num
    return fields


def _parse_weapon_block(block: str) -> tuple[str, WeaponEntry] | None:
    name_m = _NAME_RE.search(block)
    weapon_m = _WEAPON_RE.search(block)
    if not name_m or not weapon_m:
        return None
    entry = _parse_weapon_fields(weapon_m.group(1))
    if "attacks_per_second" not in entry:
        return None
    type_m = _TYPE_RE.search(block)
    if type_m:
        sub_m = _SUBTYPE_RE.search(block)
        weapon_type = f"{sub_m.group(1)} {type_m.group(1)}" if sub_m else type_m.group(1)
        entry = {"type": weapon_type, **entry}
    return name_m.group(1), entry


def parse_bases(lua_src: str) -> dict[str, WeaponEntry]:
    """Return {base name: weapon stats} for every base in one PoB2 Data/Bases file that has weapon stats."""
    bases: dict[str, WeaponEntry] = {}
    for block in _BLOCK_RE.findall(lua_src):
        parsed = _parse_weapon_block(block)
        if parsed is not None:
            bases[parsed[0]] = parsed[1]
    return bases


def _read_source(name: str, local_dir: Path | None, client: httpx.Client | None) -> str:
    if local_dir is not None:
        return (local_dir / f"{name}.lua").read_text(encoding="utf-8")
    if client is None:
        raise RuntimeError("HTTP client is required when local_dir is omitted")
    resp = client.get(RAW_URL_TEMPLATE.format(name=name))
    resp.raise_for_status()
    return resp.text


def main() -> int:
    local_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    bases: dict[str, WeaponEntry] = {}
    if local_dir is not None:
        for name in WEAPON_FILES:
            bases.update(parse_bases((local_dir / f"{name}.lua").read_text(encoding="utf-8")))
    else:
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            for name in WEAPON_FILES:
                bases.update(parse_bases(_read_source(name, None, client)))
    OUT_PATH.write_text(
        json.dumps(dict(sorted(bases.items())), indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(bases)} weapon bases to {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
