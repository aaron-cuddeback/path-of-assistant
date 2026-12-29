from __future__ import annotations

import argparse
import ast
import importlib.util
import io
import json
import re
import shutil
import subprocess
import urllib.error
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
VIEW_MJS = REPO / "formal" / "view.mjs"
TLA_PATH = REPO / "formal" / "PobEngineLifecycle.tla"
STATECHART_MD = REPO / "formal" / "statechart.md"
APP_SKILL_DIR = REPO / ".agents" / "skills" / "verify-path-of-assistant"
APP_SKILL_MD = APP_SKILL_DIR / "SKILL.md"
DRIVE_PY = APP_SKILL_DIR / "scripts" / "drive.py"
FEATURES_DIR = APP_SKILL_DIR / "features"
FORMAL_SKILL_MD = REPO / ".agents" / "skills" / "verify-pob-engine-formal" / "SKILL.md"

VALID_COLORS = frozenset({"blue", "orange", "purple", "yellow", "teal", "tan", "pink"})
EXPECTED_RULES = (
    "TypeOK",
    "NeverRunsUnsandboxed",
    "NoLeakedTempDirOrJobHandle",
    "NoSpawnWhileBackedOff",
    "LoadedBuildAlwaysConsistent",
    "NoDead",
    "NoDeadlock",
)
EXPECTED_FEATURES = (
    "auth-boundaries.md",
    "passive-tree.md",
    "item-parsing.md",
    "overlay-sse.md",
    "mcp-tools.md",
    "web-ui.md",
)
TLA_VARS = (
    "worker",
    "proc_alive",
    "user_dir_exists",
    "job_handle_open",
    "sandbox_ok",
    "sandbox_wrapped",
    "backed_off",
    "caller_step",
    "spawn_count",
    "loaded_build_ok",
)


def _load_drive_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_poa_verify_drive", DRIVE_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_frontmatter(md_path: Path) -> tuple[dict[str, object], str]:
    text = md_path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{md_path} missing YAML frontmatter start"
    _open, raw_fm, body = text.split("---\n", 2)
    loaded: object = yaml.safe_load(raw_fm)
    assert isinstance(loaded, dict), f"{md_path} frontmatter must be a mapping"
    return {str(k): v for k, v in loaded.items()}, body


def _extract_tla_actions() -> list[str]:
    text = TLA_PATH.read_text(encoding="utf-8")
    block_match = re.search(r"(?ms)^Next ==\s*(.+?)\n\s*\nSpec ==", text)
    assert block_match is not None
    actions = re.findall(r"\\/\s*([A-Za-z_][A-Za-z0-9_]*)", block_match.group(1))
    assert len(actions) == 16
    return actions


def _evaluate_view_mjs(actions: list[str]) -> dict[str, object]:
    node_bin = shutil.which("node")
    assert node_bin is not None, "node executable is required to validate formal/view.mjs"
    script = (
        "import { pathToFileURL } from 'node:url';"
        "const mod = await import(pathToFileURL(process.argv[1]).href);"
        "const actions = JSON.parse(process.argv[2]);"
        "const workers = ['stopped','booting','running','boot_failed','crashed_idle'];"
        "const steps = ['idle','checked_avail','retrying'];"
        "const states = []; const groups = [];"
        "for (const worker of workers) for (const caller_step of steps)"
        " for (const backed_off of [false, true]) for (const loaded_build_ok of [false, true]) {"
        "  const v = { worker, caller_step, backed_off, loaded_build_ok };"
        "  states.push(mod.state(v)); groups.push(mod.group(v));"
        "}"
        "const stepLabels = [];"
        "for (const action of actions) {"
        "  for (const worker of workers) for (const caller_step of steps)"
        "   for (const backed_off of [false, true]) {"
        "    const v = { worker, caller_step, backed_off, loaded_build_ok: true };"
        "    stepLabels.push(mod.step(action, v, { ...v, backed_off: !backed_off }));"
        "  }"
        "}"
        "console.log(JSON.stringify({"
        "  title: mod.title,"
        "  colors: mod.colors,"
        "  states: [...new Set(states)],"
        "  groups: [...new Set(groups)],"
        "  stepLabels: [...new Set(stepLabels)],"
        "}));"
    )
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script, str(VIEW_MJS), json.dumps(actions)],
        capture_output=True,
        text=True,
        check=True,
    )
    loaded: object = json.loads(proc.stdout)
    assert isinstance(loaded, dict)
    return {str(k): v for k, v in loaded.items()}


def _class_method_symbols(cls_node: ast.ClassDef) -> set[str]:
    return {
        f"{cls_node.name}.{member.name}"
        for member in cls_node.body
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _module_symbols_from_text(source: str, filename: str) -> set[str]:
    tree = ast.parse(source, filename=filename)
    symbols: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        if isinstance(node, ast.ClassDef):
            symbols.update(_class_method_symbols(node))
    return symbols


def _parse_symbol_line(stripped: str, current_file: str | None, by_file: dict[str, list[str]]) -> str | None:
    file_match = re.fullmatch(r"`([^`]+\.py)`:", stripped)
    if file_match:
        name = file_match.group(1)
        by_file[name] = []
        return name
    sym_match = re.fullmatch(r"-\s+`([A-Za-z_][A-Za-z0-9_.]*)`", stripped)
    if sym_match and current_file is not None:
        by_file[current_file].append(sym_match.group(1))
    return current_file


def _parse_coverage_symbols(body: str) -> dict[str, list[str]]:
    section_match = re.search(r"(?ms)^### Modeled Python files and symbols\s*(.+?)\n### ", body)
    assert section_match is not None
    by_file: dict[str, list[str]] = {}
    current_file: str | None = None
    for line in section_match.group(1).splitlines():
        current_file = _parse_symbol_line(line.strip(), current_file, by_file)
    assert by_file
    return by_file


def _assert_clean_labels(labels: object, pattern: re.Pattern[str], kind: str) -> list[str]:
    assert isinstance(labels, list) and labels
    clean: list[str] = []
    for label in labels:
        assert isinstance(label, str) and label.strip()
        assert pattern.search(label) is None, f"raw TLA+ token leaked in {kind} label: {label}"
        clean.append(label)
    return clean


def _assert_statechart_md(states: list[str]) -> None:
    md_text = STATECHART_MD.read_text(encoding="utf-8")
    mermaid_match = re.search(r"(?ms)```mermaid\s*(stateDiagram-v2.*?|---.*?stateDiagram-v2.*?)```", md_text)
    assert mermaid_match is not None
    chart = mermaid_match.group(1)
    arrows = [ln for ln in chart.splitlines() if "-->" in ln and "[*]" not in ln]
    assert 1 <= len(arrows) <= 20, f"expected <= 20 arrows, got {len(arrows)}"
    missing_states = set(states) - {s for s in states if s in chart}
    missing_rules = [rule for rule in EXPECTED_RULES if f"`{rule}`" not in md_text]
    assert not missing_states and not missing_rules


def _assert_view_metadata(info: dict[str, object]) -> None:
    title = info["title"]
    colors = info["colors"]
    groups = info["groups"]
    assert isinstance(title, str) and bool(title.strip())
    assert isinstance(colors, dict)
    assert set(colors.values()) <= VALID_COLORS
    assert isinstance(groups, list)
    assert set(groups) <= set(colors)


def test_formal_view_mjs_and_statechart_md() -> None:
    actions = _extract_tla_actions()
    info = _evaluate_view_mjs(actions)
    _assert_view_metadata(info)

    tla_var_re = re.compile(r"\b(?:" + "|".join(v for v in TLA_VARS if "_" in v) + r")\b|\bworker\s*[=']")
    action_re = re.compile("|".join(re.escape(act) for act in actions))
    states = _assert_clean_labels(info["states"], tla_var_re, "state")
    _assert_clean_labels(info["stepLabels"], action_re, "step")
    _assert_statechart_md(states)


def _read_modeled_source(rel_path: str) -> tuple[str, str]:
    full_path = REPO / rel_path
    assert full_path.is_file(), f"missing modeled file {rel_path}"
    return rel_path, full_path.read_text(encoding="utf-8")


def _assert_coverage_symbols_exist(by_file: dict[str, list[str]]) -> None:
    sources = dict(map(_read_modeled_source, by_file))
    for rel_path, symbols in by_file.items():
        defined = _module_symbols_from_text(sources[rel_path], str(REPO / rel_path))
        missing = [sym for sym in symbols if sym not in defined]
        assert not missing, f"coverage map symbols missing from {rel_path}: {missing}"


def test_formal_verification_skill_integrity() -> None:
    fm, body = _parse_frontmatter(FORMAL_SKILL_MD)
    assert fm.get("name") == "verify-pob-engine-formal"
    assert isinstance(fm.get("description"), str) and fm["description"].strip()
    assert "/statechart" in body and "scripts/statechart" not in body

    _assert_coverage_symbols_exist(_parse_coverage_symbols(body))
    refs = re.findall(r"`((?:backend|formal|scripts|tests)/[^`\s*]+)`", body)
    assert all((REPO / ref).exists() for ref in refs)

    sha_match = re.search(r"sync-commit:\s*([0-9a-f]{40})", body)
    assert sha_match is not None, "missing 40-char sync-commit SHA"
    git_bin = shutil.which("git")
    assert git_bin is not None
    check = subprocess.run([git_bin, "cat-file", "-e", f"{sha_match.group(1)}^{{commit}}"], cwd=str(REPO), check=False)
    assert check.returncode == 0, f"sync-commit {sha_match.group(1)} not found in git history"


def _assert_markdown_links(base_dir: Path, text: str, label: str) -> None:
    missing = [t for t in re.findall(r"\]\(([^)#]+)\)", text) if not (base_dir / t).is_file()]
    assert not missing, f"broken links in {label}: {missing}"


def _assert_feature_doc(fname: str, readme: str) -> None:
    fpath = FEATURES_DIR / fname
    assert fpath.is_file(), f"missing feature map file {fname}"
    content = fpath.read_text(encoding="utf-8")
    headings = ("## Sub-features", "## How to get to it (user POV)", "## Driving it with ", "## Gotchas")
    assert all(h in content for h in headings), f"{fname} missing required headings"
    assert f"({fname})" in readme, f"features/README.md missing link to {fname}"


def test_verify_app_skill_and_feature_map() -> None:
    fm, body = _parse_frontmatter(APP_SKILL_MD)
    assert fm.get("name") == "verify-path-of-assistant"
    assert isinstance(fm.get("description"), str) and fm["description"].strip()
    _assert_markdown_links(APP_SKILL_DIR, body, "SKILL.md")
    readme = (FEATURES_DIR / "README.md").read_text(encoding="utf-8")
    _assert_markdown_links(FEATURES_DIR, readme, "features/README.md")
    for fname in EXPECTED_FEATURES:
        _assert_feature_doc(fname, readme)


def test_drive_py_minimal_env_and_fail_closed_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = _load_drive_module()
    monkeypatch.setenv("GEMINI_API_KEY", "should-not-leak")
    monkeypatch.setenv("CUSTOM_SECRET_VAR", "top-secret")
    env = drive._minimal_env({"POA_TOKEN_FILE": "/tmp/tok"})
    assert env["POA_TOKEN_FILE"] == "/tmp/tok"
    assert "GEMINI_API_KEY" not in env
    assert "CUSTOM_SECRET_VAR" not in env

    with pytest.raises(RuntimeError, match="Missing token_file"):
        drive._require_token({})

    missing_tf = tmp_path / "missing_token"
    with pytest.raises(RuntimeError, match="Missing or empty server token file"):
        drive._require_token({"token_file": str(missing_tf)})

    empty_tf = tmp_path / "empty_token"
    empty_tf.write_text("  \n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Missing or empty server token file"):
        drive._require_token({"token_file": str(empty_tf)})

    valid_tf = tmp_path / "valid_token"
    valid_tf.write_text("abc123\n", encoding="utf-8")
    assert drive._require_token({"token_file": str(valid_tf)}) == "abc123"


def test_drive_py_auth_boundaries_and_web_ui_oracles(tmp_path: Path) -> None:
    drive = _load_drive_module()
    state: dict[str, object] = {"port": 8765, "url": "http://127.0.0.1:8765"}

    responses = [(401, "{}"), (401, "{}"), (401, "{}"), (403, "{}"), (403, "{}"), (403, "{}"), (410, "{}"), (410, "{}"), (410, "{}")]
    with mock.patch.object(drive, "_raw_http_probe", side_effect=responses):
        ok, payload = drive._drive_auth_boundaries(state, "tok")
    assert ok is True
    assert payload["ok"] is True
    assert len(payload["checks"]) == 9

    regressed = [(200, "{}"), *responses[1:]]
    with mock.patch.object(drive, "_raw_http_probe", side_effect=regressed):
        ok_bad, payload_bad = drive._drive_auth_boundaries(state, "tok")
    assert ok_bad is False
    assert payload_bad["checks"]["missing_token_api"]["ok"] is False

    missing_out = tmp_path / "no_out"
    ui_ok_missing, ui_payload_missing = drive._drive_web_ui(state, "tok", frontend_out=missing_out)
    assert ui_ok_missing is False
    assert "npm run build" in ui_payload_missing["error"]

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "index.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    (out_dir / "overlay.html").write_text("<html><body>overlay</body></html>", encoding="utf-8")
    with mock.patch.object(drive, "_http_request", return_value=(200, b"<html><body>ok</body></html>")):
        assert drive._drive_web_ui(state, "tok", frontend_out=out_dir)[0] is True
    with mock.patch.object(drive, "_http_request", return_value=(200, b"<html><script>new EventSource('/x')</script></html>")):
        assert drive._drive_web_ui(state, "tok", frontend_out=out_dir)[0] is False


def test_drive_py_overlay_sse_http_error() -> None:
    drive = _load_drive_module()
    state: dict[str, object] = {"port": 8765, "url": "http://127.0.0.1:8765"}
    sse_401 = urllib.error.HTTPError("http://127.0.0.1:8765/api/overlay/events", 401, "Unauthorized", Message(), io.BytesIO(b""))
    with mock.patch.object(drive.urllib.request, "urlopen", side_effect=sse_401):
        sse_ok, sse_payload = drive._drive_overlay_sse(state, "bad")
    assert sse_ok is False
    assert sse_payload == {"feature": "overlay-sse", "ok": False, "status": 401, "first_event": {}}


def test_drive_py_cleanup_preserves_evidence_dir(tmp_path: Path) -> None:
    drive = _load_drive_module()
    tmpdir = tmp_path / "server_tmp"
    tmpdir.mkdir()
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    proof = evidence_dir / "auth-boundaries.json"
    proof.write_text('{"ok": true}\n', encoding="utf-8")
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"pid": 99999999, "tmpdir": str(tmpdir)}), encoding="utf-8")

    with mock.patch.object(drive, "_stop_pid", return_value=True):
        rc = drive.cmd_cleanup(argparse.Namespace(state_file=str(state_file)))
    assert rc == 0
    assert not state_file.exists()
    assert not tmpdir.exists()
    assert proof.is_file()
    assert json.loads(proof.read_text(encoding="utf-8")) == {"ok": True}


def test_release_archive_excludes_new_formal_and_skill_files(
    load_installer: Callable[[str], ModuleType],
) -> None:
    build_release = load_installer("build_release")
    for rel in (
        "formal/view.mjs",
        "formal/statechart.md",
        ".agents/skills/verify-pob-engine-formal/SKILL.md",
        ".agents/skills/verify-path-of-assistant/features/auth-boundaries.md",
        ".agents/skills/verify-path-of-assistant/features/web-ui.md",
    ):
        assert build_release._should_include_tracked(rel) is False, f"release leaked {rel}"
