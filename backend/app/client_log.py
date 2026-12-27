from __future__ import annotations

import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

# PoE 2 Client.txt patterns (read-only log parsing — 100% ToS-safe, never touches game memory/files)
_TIMESTAMP_PREFIX = r"^(?P<ts>\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+.*?\]\s*"

ZONE_ENTERED_RE = re.compile(
    _TIMESTAMP_PREFIX
    + r":\s*(?:You have entered\s+(?P<zone>.+?)\.|(?P<zone_tr>.+?)\s+bölgesine girdiniz\.)\s*$",
    re.IGNORECASE,
)

# Universal PoE 2 zone transition line (works in English, Turkish, and all client locales)
LOADING_SCREEN_ZONE_RE = re.compile(
    _TIMESTAMP_PREFIX + r"\[LOADING SCREEN\]\s*\((?P<zone>[^)]+)\)\s*Duration\s*=",
    re.IGNORECASE,
)

LEVEL_UP_RE = re.compile(
    _TIMESTAMP_PREFIX
    + r":\s*(?P<name>[^\s(]+)\s+\((?P<cls>[^)]+)\)\s+(?:is now level|artık seviye)\s+(?P<level>\d+)\s*$",
    re.IGNORECASE,
)

AREA_GEN_RE = re.compile(
    _TIMESTAMP_PREFIX
    + r"Generating level\s+(?P<area_level>\d+)\s+area\s+\"(?P<area_id>[^\"]+)\"",
    re.IGNORECASE,
)

STEAM_LIBRARY_PATH_RE = re.compile(r'"path"\s+"([^"]+)"')

INITIAL_TAIL_BYTES = 256 * 1024  # Read only last 256 KB on startup (fast even for 500 MB logs)
_IGNORED_LOADING_ZONES = frozenset({"(null)", "null", "login"})


def _read_vdf_text(vdf: Path | None) -> str:
    if vdf is None:
        return ""
    try:
        return vdf.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _discover_steam_libraries() -> list[Path]:
    """Read Steam libraryfolders.vdf to locate custom Steam library drives on Windows & Linux."""
    home = Path.home()
    native_candidates = (
        Path(r"C:\Program Files (x86)\Steam\steamapps\libraryfolders.vdf"),
        Path(r"C:\Program Files\Steam\steamapps\libraryfolders.vdf"),
        home / ".local/share/Steam/steamapps/libraryfolders.vdf",
        home / ".steam/steam/steamapps/libraryfolders.vdf",
    )
    flatpak_candidates = (
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/libraryfolders.vdf",
        home / ".var/app/com.valvesoftware.Steam/.steam/steam/steamapps/libraryfolders.vdf",
    )
    native_vdf = next((p for p in native_candidates if p.is_file()), None)
    flatpak_vdf = next((p for p in flatpak_candidates if p.is_file()), None)
    combined_text = _read_vdf_text(native_vdf) + "\n" + _read_vdf_text(flatpak_vdf)

    roots: list[Path] = []
    seen: set[str] = set()
    for raw_path in STEAM_LIBRARY_PATH_RE.findall(combined_text):
        p = Path(raw_path.replace("\\\\", "\\"))
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            roots.append(p)
    return roots


def _resolve_override_client_txt(configured_path: str) -> Path | None:
    for raw in (configured_path, os.environ.get("POE2_CLIENT_TXT", "").strip()):
        if raw:
            candidate = Path(raw).expanduser()
            if candidate.is_file():
                return candidate
    return None


def _windows_drive_candidates() -> list[Path]:
    if sys.platform != "win32":
        return []
    rel_paths = (
        "Program Files (x86)/Steam/steamapps/common/Path of Exile 2/logs/Client.txt",
        "SteamLibrary/steamapps/common/Path of Exile 2/logs/Client.txt",
        "Games/Steam/steamapps/common/Path of Exile 2/logs/Client.txt",
        "Program Files (x86)/Grinding Gear Games/Path of Exile 2/logs/Client.txt",
        "Program Files/Grinding Gear Games/Path of Exile 2/logs/Client.txt",
        "Games/Path of Exile 2/logs/Client.txt",
    )
    return [Path(f"{drive}:/{rel}") for drive in ("C", "D", "E", "F", "G") for rel in rel_paths]


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _existing_unique_files(candidates: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            if _safe_is_file(p):
                found.append(p)
    return found


def detect_client_txt_path(configured_path: str = "") -> Path | None:
    """Locate Path of Exile 2's logs/Client.txt automatically (Steam & Standalone installs)."""
    override = _resolve_override_client_txt(configured_path)
    if override is not None:
        return override

    home = Path.home()
    candidates: list[Path] = [
        *(lib_root / "steamapps/common/Path of Exile 2/logs/Client.txt" for lib_root in _discover_steam_libraries()),
        *_windows_drive_candidates(),
        home / ".local/share/Steam/steamapps/common/Path of Exile 2/logs/Client.txt",
        home / ".steam/steam/steamapps/common/Path of Exile 2/logs/Client.txt",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/Path of Exile 2/logs/Client.txt",
    ]
    found = _existing_unique_files(candidates)
    if not found:
        return None
    found.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    return found[0]


def _parse_zone_event(stripped: str) -> dict[str, object] | None:
    m_zone = ZONE_ENTERED_RE.match(stripped)
    if m_zone:
        zone = (m_zone.group("zone") or m_zone.group("zone_tr") or "").strip()
        return {"event": "zone_entered", "timestamp": m_zone.group("ts"), "zone": zone} if zone else None
    m_loading = LOADING_SCREEN_ZONE_RE.match(stripped)
    if m_loading:
        zone = m_loading.group("zone").strip()
        if zone and zone.lower() not in _IGNORED_LOADING_ZONES:
            return {"event": "zone_entered", "timestamp": m_loading.group("ts"), "zone": zone}
    return None


def _parse_character_or_area_event(stripped: str) -> dict[str, object] | None:
    m_level = LEVEL_UP_RE.match(stripped)
    if m_level:
        return {
            "event": "level_up",
            "timestamp": m_level.group("ts"),
            "character_name": m_level.group("name").strip(),
            "character_class": m_level.group("cls").strip(),
            "character_level": int(m_level.group("level")),
        }
    m_area = AREA_GEN_RE.match(stripped)
    if m_area:
        return {
            "event": "area_generated",
            "timestamp": m_area.group("ts"),
            "area_level": int(m_area.group("area_level")),
            "area_id": m_area.group("area_id").strip(),
        }
    return None


def parse_client_log_line(line: str) -> dict[str, object] | None:
    """Parse a single PoE 2 Client.txt line into a structured event dict (or None if irrelevant)."""
    stripped = line.strip()
    if not stripped:
        return None
    return _parse_zone_event(stripped) or _parse_character_or_area_event(stripped)


@dataclass
class ClientLogState:
    found: bool = False
    log_path: str = ""
    zone: str = ""
    area_id: str = ""
    area_level: int | None = None
    character_name: str = ""
    character_class: str = ""
    character_level: int | None = None
    last_event_at: str = ""
    updated_at: float = 0.0
    recent_zones: list[dict[str, object]] = field(default_factory=lambda: [])

    def to_dict(self) -> dict[str, object]:
        return {
            "found": self.found,
            "log_path": self.log_path,
            "zone": self.zone,
            "area_id": self.area_id,
            "area_level": self.area_level,
            "character_name": self.character_name,
            "character_class": self.character_class,
            "character_level": self.character_level,
            "last_event_at": self.last_event_at,
            "updated_at": self.updated_at,
            "recent_zones": list(self.recent_zones),
        }


class ClientLogWatcher:
    """Incremental read-only tailer for Path of Exile 2's Client.txt."""

    def __init__(self, configured_path: str = "") -> None:
        self._configured_path = configured_path
        self._resolved_path: Path | None = None
        self._offset: int = 0
        self._initialized: bool = False
        self._last_redetect: float = 0.0
        self.state = ClientLogState()

    def set_path(self, new_path: str) -> dict[str, object]:
        """Override the Client.txt path and immediately re-scan its tail."""
        self._configured_path = new_path.strip()
        self._resolved_path = None
        self._offset = 0
        self._initialized = False
        self.state = ClientLogState()
        self.poll()
        return self.state.to_dict()

    def _apply_zone_entered(self, zone: str, ts: str) -> bool:
        if zone == self.state.zone and ts == self.state.last_event_at:
            return False
        self.state.zone = zone
        self.state.last_event_at = ts
        entry: dict[str, object] = {
            "zone": zone,
            "area_level": self.state.area_level,
            "timestamp": ts,
        }
        if not self.state.recent_zones or self.state.recent_zones[0].get("zone") != zone:
            self.state.recent_zones = [entry, *self.state.recent_zones[:4]]
        else:
            self.state.recent_zones[0] = entry
        return True

    def _apply_area_generated(self, ev: dict[str, object], ts: str) -> bool:
        raw_lvl = ev.get("area_level")
        area_lvl = raw_lvl if isinstance(raw_lvl, int) else None
        area_id = str(ev.get("area_id") or "")
        if area_lvl == self.state.area_level and area_id == self.state.area_id:
            return False
        self.state.area_level = area_lvl
        self.state.area_id = area_id
        self.state.last_event_at = ts
        return True

    def _apply_level_up(self, ev: dict[str, object], ts: str) -> bool:
        raw_lvl = ev.get("character_level")
        self.state.character_name = str(ev.get("character_name") or "")
        self.state.character_class = str(ev.get("character_class") or "")
        self.state.character_level = raw_lvl if isinstance(raw_lvl, int) else None
        self.state.last_event_at = ts
        return True

    def _apply_event(self, ev: dict[str, object]) -> bool:
        changed = False
        etype = ev.get("event")
        ts = str(ev.get("timestamp") or "")
        if etype == "area_generated":
            changed = self._apply_area_generated(ev, ts)
        elif etype == "zone_entered":
            changed = self._apply_zone_entered(str(ev.get("zone") or ""), ts)
        elif etype == "level_up":
            changed = self._apply_level_up(ev, ts)
        if changed:
            self.state.updated_at = time.time()
        return changed

    def _ensure_resolved_path(self) -> tuple[Path | None, bool]:
        if self._resolved_path is not None and self._resolved_path.is_file():
            return self._resolved_path, False
        now = time.time()
        if self._initialized and (now - self._last_redetect) < 15.0:
            return None, False
        self._last_redetect = now
        self._resolved_path = detect_client_txt_path(self._configured_path)
        if self._resolved_path is None:
            self._initialized = True
            was_found = self.state.found
            self.state.found = False
            self.state.log_path = self._configured_path
            return None, was_found
        self._offset = 0
        self._initialized = False
        return self._resolved_path, False

    def _prepare_offset(self, size: int) -> bool:
        if not self._initialized:
            start = max(0, size - INITIAL_TAIL_BYTES)
            self._offset = start
            self._initialized = True
            return start > 0
        if size < self._offset:
            self._offset = 0
        return False

    def _read_complete_lines(self, path: Path, jumped_mid_file: bool) -> list[str] | None:
        try:
            with path.open("rb") as fh:
                fh.seek(self._offset)
                chunk = fh.read()
        except OSError:
            return None
        last_newline = chunk.rfind(b"\n")
        if last_newline < 0:
            return None
        complete = chunk[: last_newline + 1]
        self._offset += len(complete)
        lines = complete.decode("utf-8", errors="ignore").splitlines()
        return lines[1:] if (jumped_mid_file and lines) else lines

    def _apply_lines(self, lines: list[str]) -> bool:
        any_changed = False
        for line in lines:
            ev = parse_client_log_line(line)
            if ev and self._apply_event(ev):
                any_changed = True
        return any_changed

    def poll(self) -> tuple[bool, dict[str, object]]:
        """Read any newly appended lines from Client.txt. Returns (changed, state_dict)."""
        path, lost_found = self._ensure_resolved_path()
        if path is None:
            return lost_found, self.state.to_dict()
        try:
            size = path.stat().st_size
        except OSError:
            return False, self.state.to_dict()

        changed = not self.state.found or self.state.log_path != str(path)
        self.state.found = True
        self.state.log_path = str(path)

        jumped_mid_file = self._prepare_offset(size)
        if size == self._offset:
            return changed, self.state.to_dict()

        lines = self._read_complete_lines(path, jumped_mid_file)
        if lines is not None and self._apply_lines(lines):
            changed = True
        return changed, self.state.to_dict()
