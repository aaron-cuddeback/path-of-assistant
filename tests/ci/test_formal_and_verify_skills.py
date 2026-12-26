from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import shutil
import subprocess
from collections.abc import Callable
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


def _module_symbols(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    symbols: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        if isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.add(f"{node.name}.{member.name}")
    return symbols


def _parse_coverage_symbols(body: str) -> dict[str, list[str]]:
    section_match = re.search(r"(?ms)^### Modeled Python files and symbols\s*(.+?)\n### ", body)
    assert section_match is not None
    by_file: dict[str, list[str]] = {}
    current_file: str | None = None
    for line in section_match.group(1).splitlines():
        file_match = re.fullmatch(r"`([^`]+\.py)`:", line.strip())
        if file_match:
            current_file = file_match.group(1)
            by_file[current_file] = []
            continue
        sym_match = re.fullmatch(r"-\s+`([A-Za-z_][A-Za-z0-9_.]*)`", line.strip())
        if sym_match and current_file is not None:
            by_file[current_file].append(sym_match.group(1))
    assert by_file
    return by_file


def test_formal_view_mjs_and_statechart_md() -> None:
    actions = _extract_tla_actions()
    info = _evaluate_view_mjs(actions)
    assert isinstance(info["title"], str) and info["title"].strip()
    colors = info["colors"]
    assert isinstance(colors, dict) and set(colors.values()) <= VALID_COLORS
    groups = info["groups"]
    assert isinstance(groups, list) and all(g in colors for g in groups)

    tla_var_re = re.compile(r"\b(?:" + "|".join(v for v in TLA_VARS if "_" in v) + r")\b|\bworker\s*[=']")
    states = info["states"]
    assert isinstance(states, list) and states
    for label in states:
        assert isinstance(label, str) and label.strip()
        assert tla_var_re.search(label) is None, f"raw TLA+ var leaked in state label: {label}"

    step_labels = info["stepLabels"]
    assert isinstance(step_labels, list) and step_labels
    for label in step_labels:
        assert isinstance(label, str) and label.strip()
        assert not any(act in label for act in actions), f"raw TLA+ action leaked in step label: {label}"

    md_text = STATECHART_MD.read_text(encoding="utf-8")
    mermaid_match = re.search(r"(?ms)```mermaid\s*(stateDiagram-v2.*?|---.*?stateDiagram-v2.*?)```", md_text)
    assert mermaid_match is not None
    chart = mermaid_match.group(1)
    arrows = [ln for ln in chart.splitlines() if "-->" in ln and "[*]" not in ln]
    assert 1 <= len(arrows) <= 20, f"expected <= 20 arrows, got {len(arrows)}"
    for state_label in states:
        assert state_label in chart
    for rule in EXPECTED_RULES:
        assert f"`{rule}`" in md_text


def test_formal_verification_skill_integrity() -> None:
    fm, body = _parse_frontmatter(FORMAL_SKILL_MD)
    assert fm.get("name") == "verify-pob-engine-formal"
    assert isinstance(fm.get("description"), str) and fm["description"].strip()

    assert "/statechart" in body
    assert "scripts/statechart" not in body

    by_file = _parse_coverage_symbols(body)
    for rel_path, symbols in by_file.items():
        full_path = REPO / rel_path
        assert full_path.is_file(), f"missing modeled file {rel_path}"
        defined = _module_symbols(full_path)
        for sym in symbols:
            assert sym in defined, f"coverage map symbol {sym} missing from {rel_path}"

    for ref in re.findall(r"`((?:backend|formal|scripts|tests)/[^`\s*]+)`", body):
        assert (REPO / ref).exists(), f"missing referenced path in formal SKILL.md: {ref}"

    sha_match = re.search(r"sync-commit:\s*([0-9a-f]{40})", body)
    assert sha_match is not None, "missing 40-char sync-commit SHA"
    git_bin = shutil.which("git")
    assert git_bin is not None
    check = subprocess.run([git_bin, "cat-file", "-e", f"{sha_match.group(1)}^{{commit}}"], cwd=str(REPO), check=False)
    assert check.returncode == 0, f"sync-commit {sha_match.group(1)} not found in git history"


def test_verify_app_skill_and_feature_map() -> None:
    fm, body = _parse_frontmatter(APP_SKILL_MD)
    assert fm.get("name") == "verify-path-of-assistant"
    assert isinstance(fm.get("description"), str) and fm["description"].strip()

    for target in re.findall(r"\]\(([^)#]+)\)", body):
        assert (APP_SKILL_DIR / target).is_file(), f"broken link in SKILL.md: {target}"

    readme = (FEATURES_DIR / "README.md").read_text(encoding="utf-8")
    for target in re.findall(r"\]\(([^)#]+)\)", readme):
        assert (FEATURES_DIR / target).is_file(), f"broken link in features/README.md: {target}"

    for fname in EXPECTED_FEATURES:
        fpath = FEATURES_DIR / fname
        assert fpath.is_file(), f"missing feature map file {fname}"
        content = fpath.read_text(encoding="utf-8")
        for heading in ("## Sub-features", "## How to get to it (user POV)", "## Driving it with ", "## Gotchas"):
            assert heading in content, f"{fname} missing heading prefix {heading!r}"
        assert f"({fname})" in readme, f"features/README.md missing link to {fname}"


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

    responses = [
        (401, "{}"),
        (401, "{}"),
        (401, "{}"),
        (403, "{}"),
        (403, "{}"),
        (410, "{}"),
    ]
    with mock.patch.object(drive, "_raw_http_probe", side_effect=responses):
        ok, payload = drive._drive_auth_boundaries(state, "tok")
    assert ok is True
    assert payload["ok"] is True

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
        ui_ok, _ui_payload = drive._drive_web_ui(state, "tok", frontend_out=out_dir)
    assert ui_ok is True

    with mock.patch.object(
        drive,
        "_http_request",
        return_value=(200, b"<html><script>new EventSource('/x')</script></html>"),
    ):
        ui_ok_bad, _ui_payload_bad = drive._drive_web_ui(state, "tok", frontend_out=out_dir)
    assert ui_ok_bad is False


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
