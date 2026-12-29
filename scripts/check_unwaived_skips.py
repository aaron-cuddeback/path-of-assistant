"""Fail-loud pytest JUnit XML unwaived-skip enforcer with signed waiver verification."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeGuard

_MAX_OPEN_WAIVERS = 2
_MAX_WAIVER_TTL = timedelta(days=14)
_VALID_OS = frozenset({"linux", "windows", "macos"})
_SIG_REF_RE = re.compile(r"^[A-Za-z0-9._/^~-]+$")
_UTC_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$")
_REQUIRED_WAIVER_KEYS = ("id", "target", "reason", "owner", "created_at", "expires_at", "signature_ref", "signature_kind")

# (applicable_runner_oses, file_or_module_stem, optional_test_name_prefix, required_reason_substring)
_CROSS_OS_ALLOWLIST: tuple[tuple[frozenset[str], str, str | None, str], ...] = (
    (frozenset({"linux", "macos"}), "test_windows_setup", None, "needs Windows PowerShell"),
    (frozenset({"linux", "macos"}), "test_pob_sandbox", "test_windows_job_object_suspended_assign_and_resume", "Windows live Job Object test"),
    (frozenset({"linux", "macos"}), "test_windows_overlay_headless", None, "Windows-only live Job Object"),
    (frozenset({"windows", "macos"}), "test_pob_sandbox", "test_pob_sandbox_fails_closed_when_unshare_missing", "Linux unshare fail-closed test"),
    (frozenset({"windows", "macos"}), "test_pob_sandbox", "test_pob_sandbox_blocks_network_sets_nnp_rlimits_and_minimal_env", "Linux unshare sandbox test"),
    (frozenset({"windows", "macos"}), "test_pob_sandbox", "test_linux_fs_isolation_masks_home_and_enforces_ro_binds", "Linux mount namespace FS isolation test"),
    (frozenset({"windows", "macos"}), "test_linux_support", "test_real_linux_luajit_runs_utf8_fallback", "Requires Linux with libluajit-5.1 installed"),
    (frozenset({"windows", "macos"}), "test_linux_support", "test_headless_lua_strips_directive_after_utf8_bom_and_reports_clean_errors", "Requires Linux with libluajit-5.1 installed"),
    (frozenset({"windows"}), "test_tla_trace_validation", "test_run_verification_isolates_poa_temp_dirs_from_system_tmp", "POSIX SIGINT trace scenario is skipped on Windows"),
    (frozenset({"windows"}), "test_tla_trace_validation", "test_verify_pob_tla_traces_cli_passes", "POSIX SIGINT trace scenario is skipped on Windows"),
    (frozenset({"windows"}), "test_token_tla", "test_verify_token_tla_cli_passes", "POSIX SIGINT trace scenario is skipped on Windows"),
)

_MISSING_TOOL_SUBSTRINGS = (
    "luajit", "libluajit", "pyright", "ruff", "tla2tools",
    "java executable", "frontend/out", "frontend sources", "bash not available", "hypothesis",
)
_POB2_GAP_SUBSTRINGS = (
    "Path of Building 2 is not installed",
    "POA_POB2_DIR and POA_LUAJIT_LIB required",
    "POA_POB2_DIR and POA_LUAJIT_LIB not set",
)


@dataclass(frozen=True)
class SkipCase:
    node: str
    stem: str
    test_name: str
    reason: str
    source: str


@dataclass(frozen=True)
class Waiver:
    waiver_id: str
    target: str
    reason: str
    owner: str
    expires_at: datetime
    signature_ref: str
    signature_kind: str
    signature_format: str
    digest: str


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _parse_utc(raw: object, label: str) -> datetime:
    if not isinstance(raw, str) or _UTC_TS_RE.fullmatch(raw) is None:
        raise ValueError(f"waiver {label} must be an explicit UTC ISO-8601 timestamp: {raw!r}")
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC)


def _canonical_waiver_digest(entry: dict[str, object]) -> str:
    payload = {k: v for k, v in entry.items() if k not in ("signature_ref", "signature_kind")}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _validate_waiver_sig(entry: dict[str, object]) -> tuple[str, str, str]:
    sig_kind = str(entry["signature_kind"])
    sig_ref = str(entry["signature_ref"])
    sig_fmt = str(entry.get("signature_format", "ssh"))
    if sig_kind not in ("commit", "tag") or sig_fmt not in ("ssh", "gpg"):
        raise ValueError(f"waiver {entry['id']!r} has invalid signature_kind/signature_format")
    if _SIG_REF_RE.fullmatch(sig_ref) is None or sig_ref.startswith("-"):
        raise ValueError(f"waiver {entry['id']!r} has unsafe signature_ref: {sig_ref!r}")
    return sig_kind, sig_ref, sig_fmt


def _parse_single_waiver(raw: object) -> Waiver:
    if not _is_obj_dict(raw):
        raise ValueError("waiver entry must be a JSON object")
    entry = {str(k): v for k, v in raw.items()}
    missing = [k for k in _REQUIRED_WAIVER_KEYS if not isinstance(entry.get(k), str) or not str(entry[k]).strip()]
    if missing:
        raise ValueError(f"waiver missing required string field(s): {', '.join(missing)}")
    created = _parse_utc(entry["created_at"], "created_at")
    expires = _parse_utc(entry["expires_at"], "expires_at")
    if expires <= created or (expires - created) > _MAX_WAIVER_TTL:
        raise ValueError(f"waiver {entry['id']!r} TTL must be > 0 and <= 14 days")
    sig_kind, sig_ref, sig_fmt = _validate_waiver_sig(entry)
    return Waiver(
        waiver_id=str(entry["id"]),
        target=str(entry["target"]),
        reason=str(entry["reason"]),
        owner=str(entry["owner"]),
        expires_at=expires,
        signature_ref=sig_ref,
        signature_kind=sig_kind,
        signature_format=sig_fmt,
        digest=_canonical_waiver_digest(entry),
    )


def _git_verify_cmd(waiver: Waiver, allowed_signers: Path) -> list[str]:
    prefix = ["git"]
    if waiver.signature_format == "ssh":
        if not allowed_signers.is_file() or allowed_signers.is_symlink() or not allowed_signers.read_text(encoding="utf-8").strip():
            raise ValueError(f"waiver {waiver.waiver_id!r} requires non-empty allowed_signers file: {allowed_signers}")
        prefix.extend(["-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={allowed_signers.resolve().as_posix()}"])
    subcmd = "verify-commit" if waiver.signature_kind == "commit" else "verify-tag"
    return [*prefix, subcmd, waiver.signature_ref]


def _signed_payload_text(root: Path, waiver: Waiver) -> str:
    cmd = ["git", "show", "-s", "--format=%B", waiver.signature_ref]
    if waiver.signature_kind == "tag":
        cmd = ["git", "for-each-ref", "--format=%(contents)", f"refs/tags/{waiver.signature_ref}"]
    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False, timeout=15)
    if proc.returncode != 0:
        raise ValueError(f"waiver {waiver.waiver_id!r} could not read signed {waiver.signature_kind} message")
    return proc.stdout


def _verify_waiver_signature(root: Path, waiver: Waiver, allowed_signers: Path) -> None:
    cmd = _git_verify_cmd(waiver, allowed_signers)
    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False, timeout=15)
    if proc.returncode != 0:
        raise ValueError(f"waiver {waiver.waiver_id!r} failed cryptographic verification: {proc.stderr.strip()}")
    signed_text = _signed_payload_text(root, waiver)
    if waiver.digest not in signed_text:
        raise ValueError(f"waiver {waiver.waiver_id!r} digest {waiver.digest} not bound to signed {waiver.signature_kind}")


def _read_waiver_entries(waivers_path: Path) -> list[object]:
    parsed: object = json.loads(waivers_path.read_text(encoding="utf-8"))
    if _is_obj_dict(parsed) and _is_obj_list(parsed.get("waivers")):
        raw_list = parsed["waivers"]
        return list(raw_list) if _is_obj_list(raw_list) else []
    raise ValueError("policy/exceptions.json must be an object with a 'waivers' array")


def load_verified_waivers(root: Path, waivers_path: Path, allowed_signers: Path, now: datetime) -> list[Waiver]:
    if waivers_path.is_symlink():
        raise ValueError(f"symlinked waiver file disallowed: {waivers_path}")
    if not waivers_path.is_file():
        return []
    waivers = [_parse_single_waiver(item) for item in _read_waiver_entries(waivers_path)]
    open_waivers = [w for w in waivers if now < w.expires_at]
    if len(open_waivers) > _MAX_OPEN_WAIVERS:
        raise ValueError(f"too many open waivers: {len(open_waivers)} > max {_MAX_OPEN_WAIVERS}")
    for w in open_waivers:
        _verify_waiver_signature(root, w, allowed_signers)
    return open_waivers


def _stem_from_case(file_attr: str, classname: str) -> str:
    if file_attr:
        return Path(file_attr.replace("\\", "/")).stem
    return classname.rsplit(".", 1)[-1] if classname else ""


def parse_junit_skips(junit_path: Path) -> list[SkipCase]:
    raw = junit_path.read_bytes()
    upper = raw.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ValueError(f"unsafe XML DTD/ENTITY rejected in {junit_path}")
    tree_root = ET.fromstring(raw.decode("utf-8", errors="replace"))
    cases: list[SkipCase] = []
    for tc in tree_root.iter("testcase"):
        skip_el = tc.find("skipped")
        if skip_el is None:
            continue
        file_attr = tc.attrib.get("file", "").replace("\\", "/")
        classname = tc.attrib.get("classname", "")
        name = tc.attrib.get("name", "")
        reason = (skip_el.attrib.get("message") or skip_el.text or "").strip()
        node = f"{file_attr or classname}::{name}"
        cases.append(SkipCase(node=node, stem=_stem_from_case(file_attr, classname), test_name=name, reason=reason, source=junit_path.name))
    return cases


def _matches_cross_os(runner_os: str, case: SkipCase) -> bool:
    base_name = case.test_name.split("[", 1)[0]
    for oses, stem, test_prefix, reason_sub in _CROSS_OS_ALLOWLIST:
        if runner_os not in oses or case.stem != stem:
            continue
        if test_prefix is not None and base_name != test_prefix:
            continue
        if reason_sub in case.reason:
            return True
    return False


def _is_missing_tool_skip(case: SkipCase) -> bool:
    lowered = case.reason.lower()
    return any(tok in lowered for tok in _MISSING_TOOL_SUBSTRINGS)


def _is_pob2_gap(case: SkipCase) -> bool:
    return any(tok in case.reason for tok in _POB2_GAP_SUBSTRINGS)


def _matching_waiver(case: SkipCase, waivers: list[Waiver], *, is_pob2: bool) -> Waiver | None:
    for w in waivers:
        if is_pob2 and w.target == "pob2_binary_gap":
            return w
        if w.target in (case.node, case.stem, f"{case.stem}::{case.test_name.split('[', 1)[0]}"):
            return w
    return None


def classify_skip(runner_os: str, case: SkipCase, waivers: list[Waiver], *, strict_waivers: bool) -> tuple[str, str]:
    if _matches_cross_os(runner_os, case):
        return "CROSS_OS", "non-applicable on this runner OS (covered by target OS job)"
    pob2 = _is_pob2_gap(case)
    if not pob2 and _is_missing_tool_skip(case):
        return "MISSING_TOOL", f"required tool missing: {case.reason}"
    waiver = _matching_waiver(case, waivers, is_pob2=pob2)
    if waiver is not None:
        return "WAIVED", f"signed waiver {waiver.waiver_id} (expires {waiver.expires_at.isoformat()})"
    if pob2:
        if strict_waivers:
            return "UNWAIVED_POB2_GAP", f"PoB2 binary gap requires signed waiver under --strict-waivers: {case.reason}"
        return "POB2_GAP_WARN", f"documented proprietary PoB2 binary gap: {case.reason}"
    return "UNEXPECTED", f"uncategorized/unwaived skip: {case.reason}"


def _emit_summary(runner_os: str, buckets: dict[str, list[SkipCase]], strict_waivers: bool) -> None:
    counts = {k: len(v) for k, v in buckets.items()}
    print(f"SKIP_GATE os={runner_os} strict={int(strict_waivers)} counts={json.dumps(counts, sort_keys=True)}")
    if buckets["POB2_GAP_WARN"]:
        sample = buckets["POB2_GAP_WARN"][0].node
        print(
            f"::warning::POB2_BINARY_GAP count={len(buckets['POB2_GAP_WARN'])} "
            f"(first={sample}). Provide a signed waiver in policy/exceptions.json with target='pob2_binary_gap' "
            "before enabling --strict-waivers."
        )
    for key in ("MISSING_TOOL", "UNWAIVED_POB2_GAP", "UNEXPECTED"):
        for case in buckets[key]:
            print(f"FAIL [{key}] {case.node} ({case.source}): {case.reason}", file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--os", dest="runner_os", required=True, choices=sorted(_VALID_OS))
    parser.add_argument("--junitxml", dest="junitxml", action="append", required=True, type=Path)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--waivers", type=Path, default=None)
    parser.add_argument("--allowed-signers", type=Path, default=None)
    parser.add_argument("--strict-waivers", action="store_true")
    parser.add_argument("--now", default=None)
    parser.add_argument("--summary-json", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    root = args.root.resolve()
    waivers_path = args.waivers if args.waivers is not None else (root / "policy" / "exceptions.json")
    signers_path = args.allowed_signers if args.allowed_signers is not None else (root / "policy" / "allowed_signers")
    now = _parse_utc(args.now, "--now") if args.now else datetime.now(tz=UTC)
    try:
        waivers = load_verified_waivers(root, waivers_path, signers_path, now)
        cases = [case for xml_path in args.junitxml for case in parse_junit_skips(xml_path)]
    except (OSError, ValueError, ET.ParseError, json.JSONDecodeError) as exc:
        print(f"FAIL [GATE_ERROR] {exc}", file=sys.stderr)
        return 1
    buckets: dict[str, list[SkipCase]] = {
        "CROSS_OS": [], "WAIVED": [], "POB2_GAP_WARN": [],
        "MISSING_TOOL": [], "UNWAIVED_POB2_GAP": [], "UNEXPECTED": [],
    }
    for case in cases:
        kind, _detail = classify_skip(args.runner_os, case, waivers, strict_waivers=args.strict_waivers)
        buckets[kind].append(case)
    _emit_summary(args.runner_os, buckets, args.strict_waivers)
    if args.summary_json is not None:
        summary = {"os": args.runner_os, "counts": {k: len(v) for k, v in buckets.items()}, "total_skips": len(cases)}
        args.summary_json.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    failed = any(buckets[k] for k in ("MISSING_TOOL", "UNWAIVED_POB2_GAP", "UNEXPECTED"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
