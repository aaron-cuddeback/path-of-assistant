"""Unit and ephemeral SSH-key cryptographic waiver tests for scripts/check_unwaived_skips.py."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load_gate() -> ModuleType:
    path = REPO / "scripts" / "check_unwaived_skips.py"
    spec = importlib.util.spec_from_file_location("_poa_skip_gate_test", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_junit(path: Path, cases: list[tuple[str, str, str, str | None]]) -> Path:
    parts = ['<?xml version="1.0" encoding="utf-8"?><testsuite name="pytest">']
    for file_attr, cls_name, name, skip_msg in cases:
        file_part = f' file="{file_attr}"' if file_attr else ""
        if skip_msg is None:
            parts.append(f'<testcase{file_part} classname="{cls_name}" name="{name}"/>')
        else:
            parts.append(
                f'<testcase{file_part} classname="{cls_name}" name="{name}">'
                f'<skipped type="pytest.skip" message="{skip_msg}"/></testcase>'
            )
    parts.append("</testsuite>")
    path.write_text("".join(parts), encoding="utf-8")
    return path


def _init_ssh_signed_repo(tmp_path: Path, message_fn: object) -> tuple[Path, Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    key = tmp_path / "id_ed25519"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    pub = key.with_suffix(".pub").read_text(encoding="utf-8").strip()
    signers = tmp_path / "allowed_signers"
    signers.write_text(f"operator@example.com {pub}\n", encoding="utf-8")
    env_cfg = [
        "-c", "user.name=Operator",
        "-c", "user.email=operator@example.com",
        "-c", "gpg.format=ssh",
        "-c", f"user.signingkey={key.as_posix()}",
    ]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "README.md").write_text("ok\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    msg = message_fn() if callable(message_fn) else str(message_fn)
    subprocess.run(["git", *env_cfg, "commit", "-q", "-S", "-m", msg], cwd=repo, check=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(["git", *env_cfg, "tag", "-s", "waiver-v1", "-m", msg], cwd=repo, check=True)
    return repo, signers, sha, "waiver-v1"


def _waiver_payload(wid: str, target: str, created: str, expires: str) -> dict[str, object]:
    return {
        "id": wid,
        "target": target,
        "reason": "Proprietary PoB2 unavailable on hosted CI",
        "owner": "operator@example.com",
        "created_at": created,
        "expires_at": expires,
    }


def _digest(entry: dict[str, object]) -> str:
    raw = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def test_cross_os_allowlist_and_missing_tool_hard_fail(tmp_path: Path) -> None:
    gate = _load_gate()
    win_only = _write_junit(
        tmp_path / "win.xml",
        [
            ("backend/tests/test_windows_setup.py", "backend.tests.test_windows_setup", "test_ps1", "needs Windows PowerShell"),
            ("backend/tests/test_pob_sandbox.py", "backend.tests.test_pob_sandbox", "test_windows_job_object_suspended_assign_and_resume", "Windows live Job Object test"),
            ("backend/tests/test_windows_overlay_headless.py", "backend.tests.test_windows_overlay_headless", "test_live", "Windows-only live Job Object, DPAPI/ACL, and headless overlay harness"),
        ],
    )
    assert gate.main(["--os", "linux", "--junitxml", str(win_only)]) == 0
    assert gate.main(["--os", "macos", "--junitxml", str(win_only)]) == 0
    assert gate.main(["--os", "windows", "--junitxml", str(win_only)]) == 1

    linux_only = _write_junit(
        tmp_path / "lin.xml",
        [
            ("backend/tests/test_pob_sandbox.py", "backend.tests.test_pob_sandbox", "test_pob_sandbox_fails_closed_when_unshare_missing", "Linux unshare fail-closed test"),
            ("backend/tests/test_linux_support.py", "backend.tests.test_linux_support", "test_real_linux_luajit_runs_utf8_fallback", "Requires Linux with libluajit-5.1 installed"),
        ],
    )
    assert gate.main(["--os", "windows", "--junitxml", str(linux_only)]) == 0
    assert gate.main(["--os", "macos", "--junitxml", str(linux_only)]) == 0
    assert gate.main(["--os", "linux", "--junitxml", str(linux_only)]) == 1

    posix_tla = _write_junit(
        tmp_path / "tla.xml",
        [("tests/ci/test_token_tla.py", "tests.ci.test_token_tla", "test_verify_token_tla_cli_passes", "POSIX SIGINT trace scenario is skipped on Windows")],
    )
    assert gate.main(["--os", "windows", "--junitxml", str(posix_tla)]) == 0
    assert gate.main(["--os", "linux", "--junitxml", str(posix_tla)]) == 1
    assert gate.main(["--os", "macos", "--junitxml", str(posix_tla)]) == 1

    missing_tools = _write_junit(
        tmp_path / "tools.xml",
        [
            ("backend/tests/test_wave1_hardening.py", "t", "test_jail", "luajit binary not installed on this host"),
            ("tests/ci/test_type_contracts.py", "t", "test_pyright", "pyright binary not installed"),
            ("tests/ci/test_fitness_mutation.py", "t", "test_ratchet", "ruff and pyright are required"),
            ("tests/ci/test_token_tla.py", "t", "test_tla", "TLA2TOOLS jar or java executable is not configured"),
        ],
    )
    for os_name in ("linux", "windows", "macos"):
        assert gate.main(["--os", os_name, "--junitxml", str(missing_tools)]) == 1


def test_pob2_gap_warns_by_default_and_requires_signed_waiver_in_strict(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = _load_gate()
    pob_xml = _write_junit(
        tmp_path / "pob.xml",
        [
            ("backend/tests/test_pob_engine.py", "t", "test_real", "Path of Building 2 is not installed"),
            ("backend/tests/test_pob_sandbox.py", "t", "test_jail", "POA_POB2_DIR and POA_LUAJIT_LIB required"),
            ("tests/characterization/test_golden_baseline.py", "t", "test_gold", "POA_POB2_DIR and POA_LUAJIT_LIB not set"),
        ],
    )
    assert gate.main(["--os", "linux", "--junitxml", str(pob_xml)]) == 0
    out = capsys.readouterr().out
    assert "POB2_BINARY_GAP count=3" in out
    assert gate.main(["--os", "linux", "--strict-waivers", "--junitxml", str(pob_xml)]) == 1

    unexpected = _write_junit(tmp_path / "unexp.xml", [("backend/tests/test_x.py", "t", "test_x", "mystery skip")])
    assert gate.main(["--os", "linux", "--junitxml", str(unexpected)]) == 1

    bad_xml = tmp_path / "dtd.xml"
    bad_xml.write_text('<!DOCTYPE x [<!ENTITY e "1">]><testsuite/>', encoding="utf-8")
    assert gate.main(["--os", "linux", "--junitxml", str(bad_xml)]) == 1


def test_ephemeral_ssh_signed_waivers_commit_tag_and_rejections(tmp_path: Path) -> None:
    gate = _load_gate()
    base_entry = _waiver_payload("w-pob2", "pob2_binary_gap", "2026-12-20T00:00:00Z", "2027-01-02T00:00:00Z")
    good_digest = _digest(base_entry)
    repo, signers, sha, tag = _init_ssh_signed_repo(tmp_path, f"waiver w-pob2 {good_digest}")
    pob_xml = _write_junit(
        tmp_path / "pob.xml",
        [("backend/tests/test_pob_engine.py", "t", "test_real", "Path of Building 2 is not installed")],
    )
    waivers_file = repo / "policy" / "exceptions.json"
    waivers_file.parent.mkdir(parents=True, exist_ok=True)
    summary_file = tmp_path / "summary.json"

    for sig_kind, sig_ref in (("commit", sha), ("tag", tag)):
        entry = {**base_entry, "signature_kind": sig_kind, "signature_ref": sig_ref}
        waivers_file.write_text(json.dumps({"waivers": [entry]}), encoding="utf-8")
        rc = gate.main([
            "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
            "--allowed-signers", str(signers), "--strict-waivers",
            "--now", "2026-12-29T12:00:00Z", "--junitxml", str(pob_xml),
            "--summary-json", str(summary_file),
        ])
        assert rc == 0
        assert json.loads(summary_file.read_text(encoding="utf-8"))["counts"]["WAIVED"] == 1

    # Expired waiver fails
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
        "--allowed-signers", str(signers), "--strict-waivers",
        "--now", "2027-01-03T00:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1

    # Tampered reason breaks digest match
    tampered = {**base_entry, "reason": "tampered", "signature_kind": "commit", "signature_ref": sha}
    waivers_file.write_text(json.dumps({"waivers": [tampered]}), encoding="utf-8")
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
        "--allowed-signers", str(signers), "--strict-waivers",
        "--now", "2026-12-29T12:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1

    # TTL > 14 days fails
    too_long = {**_waiver_payload("w-long", "pob2_binary_gap", "2026-12-01T00:00:00Z", "2026-12-20T00:00:00Z"), "signature_kind": "commit", "signature_ref": sha}
    waivers_file.write_text(json.dumps({"waivers": [too_long]}), encoding="utf-8")
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
        "--allowed-signers", str(signers), "--strict-waivers",
        "--now", "2026-12-10T00:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1

    # More than 2 open waivers fails
    three = [{**base_entry, "id": f"w-{i}", "signature_kind": "commit", "signature_ref": sha} for i in range(3)]
    waivers_file.write_text(json.dumps({"waivers": three}), encoding="utf-8")
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
        "--allowed-signers", str(signers), "--strict-waivers",
        "--now", "2026-12-29T12:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1

    # Flag-like signature_ref fails
    flag_ref = {**base_entry, "signature_kind": "commit", "signature_ref": "--help"}
    waivers_file.write_text(json.dumps({"waivers": [flag_ref]}), encoding="utf-8")
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
        "--allowed-signers", str(signers), "--strict-waivers",
        "--now", "2026-12-29T12:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1

    # Wrong signer fails
    bad_signers = tmp_path / "wrong_signers"
    other_key = tmp_path / "other_ed25519"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other_key)], check=True)
    bad_signers.write_text(f"other@example.com {other_key.with_suffix('.pub').read_text(encoding='utf-8').strip()}\n", encoding="utf-8")
    good_entry = {**base_entry, "signature_kind": "commit", "signature_ref": sha}
    waivers_file.write_text(json.dumps({"waivers": [good_entry]}), encoding="utf-8")
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
        "--allowed-signers", str(bad_signers), "--strict-waivers",
        "--now", "2026-12-29T12:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1

    # Symlinked waivers or allowed_signers must be rejected (before resolve())
    sym_waivers = tmp_path / "sym_exceptions.json"
    sym_waivers.symlink_to(waivers_file)
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(sym_waivers),
        "--allowed-signers", str(signers), "--strict-waivers",
        "--now", "2026-12-29T12:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1
    sym_signers = tmp_path / "sym_allowed_signers"
    sym_signers.symlink_to(signers)
    assert gate.main([
        "--os", "linux", "--root", str(repo), "--waivers", str(waivers_file),
        "--allowed-signers", str(sym_signers), "--strict-waivers",
        "--now", "2026-12-29T12:00:00Z", "--junitxml", str(pob_xml),
    ]) == 1
