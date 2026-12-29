"""F11 workflow YAML orchestration, composite actions, and hash-lockfile verification."""

from __future__ import annotations

import functools
import hashlib
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, TypeGuard

__all__ = [
    "_check_workflow_hashes", "_validate_workflow_dir_entries",
    "check_composite_actions", "check_workflow_yaml_hygiene", "load_and_check_workflows",
]

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)
_is_obj_dict = _FC.is_obj_dict
_is_obj_list = _FC.is_obj_list
_as_str_dict = _FC.as_str_dict

_S = _FC.load_sib(__file__, "_fitness_f11_shell.py", "_poa_fitness_f11_shell")
_P = _FC.load_sib(__file__, "_fitness_f11_pipefail.py", "_poa_fitness_f11_pipefail")
_Y = _FC.load_sib(__file__, "_fitness_f11_yaml.py", "_poa_fitness_f11_yaml")
_WORKFLOW_KEY_RE = _S._WORKFLOW_KEY_RE
_SHA256_HEX_RE = _S._SHA256_HEX_RE
_VERIFY_KW_RE = _S._VERIFY_KW_RE
_strip_shell_comments_and_join = _S._strip_shell_comments_and_join
_env_key_set = _S._env_key_set
_is_continue_on_error_enabled = _S._is_continue_on_error_enabled
_is_always_false_if = _S._is_always_false_if
_resolve_step_shell = _P._resolve_step_shell
_check_verify_step_metadata = _Y._check_verify_step_metadata
_check_shell_lines = _Y._check_shell_lines

_LoadYamlFn = Callable[[Path], tuple[ModuleType, type[Exception]]]
_OptStrFn = Callable[..., str | None]


def _fast_safe_yaml_load(yaml_mod: object, safe_load: Callable[..., object], text: str) -> object:
    c_loader = getattr(yaml_mod, "CSafeLoader", None)
    load_fn = getattr(yaml_mod, "load", None)
    if c_loader is not None and callable(load_fn):
        return load_fn(text, Loader=c_loader)
    return safe_load(text)


def _load_workflow_mapping(text: str, rel: str, target_root: Path, load_pyyaml: _LoadYamlFn) -> tuple[dict[object, object] | None, str | None]:
    yaml_mod, yaml_err_cls = load_pyyaml(target_root)
    safe_load = getattr(yaml_mod, "safe_load", None)
    if not callable(safe_load):
        return None, "PyYAML unavailable or shadowed"
    try:
        raw_doc = _fast_safe_yaml_load(yaml_mod, safe_load, text)
    except yaml_err_cls as exc:
        return None, f"invalid workflow YAML in {rel}: {exc}"
    if not _is_obj_dict(raw_doc):
        return None, f"invalid workflow YAML in {rel}: root must be a mapping"
    return raw_doc, None


def _check_workflow_step(
    raw_doc: dict[object, object], job_dict: dict[str, object], step_dict: dict[str, object],
    meta: tuple[tuple[bool, bool], str, set[str]], ci_checks: tuple[_OptStrFn, _OptStrFn],
) -> str | None:
    raw_run = step_dict.get("run")
    if not isinstance(raw_run, str):
        return None
    job_flags, ctx, job_env = meta
    eff_shell = _resolve_step_shell(raw_doc, job_dict, step_dict)
    if_err = ci_checks[0](step_dict.get("if"), raw_run, ctx)
    if if_err:
        return if_err
    logical_lines = _strip_shell_comments_and_join(raw_run)
    if _VERIFY_KW_RE.search("\n".join(logical_lines)):
        meta_err = _check_verify_step_metadata(step_dict, job_flags, eff_shell, ctx)
        if meta_err:
            return meta_err
    shell_err = _check_shell_lines(logical_lines, eff_shell, job_env | _env_key_set(step_dict.get("env")), ctx)
    return shell_err or ci_checks[1](raw_run, eff_shell, ctx)


def _check_workflow_job(
    raw_doc: dict[object, object], job_ref: tuple[str, str], job_dict: dict[str, object],
    doc_env: set[str], ci_checks: tuple[_OptStrFn, _OptStrFn],
) -> str | None:
    raw_steps = job_dict.get("steps")
    if not _is_obj_list(raw_steps):
        return None
    rel, job_id = job_ref
    job_env = doc_env | _env_key_set(job_dict.get("env"))
    job_flags = (_is_continue_on_error_enabled(job_dict.get("continue-on-error")), _is_always_false_if(job_dict.get("if")))
    for idx, raw_step in enumerate(raw_steps):
        step_dict = _as_str_dict(raw_step)
        if step_dict is None:
            continue
        err = _check_workflow_step(raw_doc, job_dict, step_dict, (job_flags, f"{rel} ({job_id}#{idx})", job_env), ci_checks)
        if err:
            return err
    return None


def check_workflow_yaml_hygiene(
    text: str, rel: str, target_root: Path, load_pyyaml: _LoadYamlFn, ci_checks: tuple[_OptStrFn, _OptStrFn],
) -> str | None:
    raw_doc, load_err = _load_workflow_mapping(text, rel, target_root, load_pyyaml)
    if load_err or raw_doc is None:
        return load_err
    raw_jobs = raw_doc.get("jobs")
    if not _is_obj_dict(raw_jobs):
        return None
    doc_env = _env_key_set(raw_doc.get("env"))
    for raw_job_id, raw_job in raw_jobs.items():
        job_dict = _as_str_dict(raw_job)
        if job_dict is None:
            continue
        job_id = raw_job_id if isinstance(raw_job_id, str) else str(raw_job_id)
        if (err := _check_workflow_job(raw_doc, (rel, job_id), job_dict, doc_env, ci_checks)) is not None:
            return err
    return None


def _workflow_sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _load_workflow_lock_entries(root: Path) -> tuple[dict[str, object] | None, str | None]:
    policy_dir = root / "policy"
    if policy_dir.is_symlink():
        return None, "policy directory must not be a symlink"
    lock_path = policy_dir / "workflow-hashes.json"
    if lock_path.is_symlink() or not lock_path.is_file():
        return None, "missing or symlinked policy/workflow-hashes.json"
    try:
        raw_lock: object = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"invalid policy/workflow-hashes.json: {exc}"
    lock_dict = _as_str_dict(raw_lock)
    if lock_dict is None:
        return None, "invalid policy/workflow-hashes.json: root must be a mapping"
    entries = _as_str_dict(lock_dict.get("workflows"))
    if entries is None:
        return None, "invalid policy/workflow-hashes.json: 'workflows' must be a mapping"
    return entries, None


def _parse_expected_workflow_hashes(entries: dict[str, object]) -> tuple[dict[str, str] | None, str | None]:
    expected: dict[str, str] = {}
    seen_cf: set[str] = set()
    for key, val in entries.items():
        if _WORKFLOW_KEY_RE.fullmatch(key) is None:
            return None, f"invalid workflow lockfile key '{key}' in policy/workflow-hashes.json"
        key_cf = key.casefold()
        if key_cf in seen_cf:
            return None, f"duplicate case-folded workflow lockfile key '{key}' in policy/workflow-hashes.json"
        seen_cf.add(key_cf)
        if not isinstance(val, str) or _SHA256_HEX_RE.fullmatch(val) is None:
            return None, f"invalid sha256 digest for '{key}' in policy/workflow-hashes.json"
        expected[key] = val
    return expected, None


def _compare_workflow_hashes(expected: dict[str, str], actual: dict[str, str]) -> str | None:
    extra = sorted(set(actual) - set(expected))
    if extra:
        return f"unapproved workflow file(s) missing from policy/workflow-hashes.json: {', '.join(extra)}"
    missing = sorted(set(expected) - set(actual))
    if missing:
        return f"workflow file(s) listed in policy/workflow-hashes.json are missing: {', '.join(missing)}"
    for key in sorted(expected):
        if actual[key] != expected[key]:
            return (
                f"workflow hash mismatch for {key}: expected {expected[key]}, got {actual[key]} "
                "(review the diff and update policy/workflow-hashes.json intentionally)"
            )
    return None


def _check_workflow_hashes(root: Path, workflows: list[Path] | dict[str, bytes]) -> str | None:
    entries, load_err = _load_workflow_lock_entries(root)
    if load_err or entries is None:
        return load_err
    expected, parse_err = _parse_expected_workflow_hashes(entries)
    if parse_err or expected is None:
        return parse_err
    if isinstance(workflows, dict):
        actual = {rel: _workflow_sha256_bytes(raw) for rel, raw in workflows.items()}
    else:
        actual = {wf.relative_to(root).as_posix(): _workflow_sha256_bytes(wf.read_bytes()) for wf in workflows}
    return _compare_workflow_hashes(expected, actual)


def _validate_workflow_dir_entries(root: Path, wf_dir: Path) -> tuple[list[Path], str | None]:
    workflows: list[Path] = []
    for entry in sorted(wf_dir.iterdir()):
        rel = entry.relative_to(root).as_posix()
        if entry.is_symlink():
            return [], f"symlinked workflow entry disallowed: {rel}"
        if not entry.is_file():
            return [], f"non-file entry disallowed in .github/workflows: {rel}"
        if entry.suffix.lower() not in (".yml", ".yaml"):
            return [], f"unexpected non-workflow file in .github/workflows: {rel}"
        workflows.append(entry)
    return workflows, None


def _has_symlink_ancestor(root: Path, entry: Path) -> bool:
    cur = entry
    while cur != root:
        if cur.is_symlink():
            return True
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent
    return False


def _read_workflow_entry(root: Path, entry: Path) -> tuple[str, bytes, str, str | None]:
    rel = entry.relative_to(root).as_posix()
    if _has_symlink_ancestor(root, entry):
        return rel, b"", "", f"symlinked workflow/action entry disallowed: {rel}"
    try:
        raw = entry.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return rel, b"", "", f"unreadable workflow file {rel}: {exc}"
    return rel, raw, text, None



def _is_path_list(val: object) -> TypeGuard[list[Path]]:
    return _is_obj_list(val) and all(isinstance(x, Path) for x in val)


def _check_composite_action_entry(
    root: Path, entry: tuple[str, bytes, str, str | None], load_pyyaml: _LoadYamlFn, ci_checks: tuple[_OptStrFn, _OptStrFn],
) -> str | None:
    rel, _raw, text, read_err = entry
    if read_err:
        return read_err
    raw_doc, load_err = _load_workflow_mapping(text, rel, root, load_pyyaml)
    if load_err or raw_doc is None:
        return load_err
    runs = _as_str_dict(raw_doc.get("runs"))
    return None if runs is None else _check_workflow_job(raw_doc, (rel, "composite"), runs, set(), ci_checks)


def check_composite_actions(root: Path, collect_actions: Callable[..., object], load_pyyaml: _LoadYamlFn, ci_checks: tuple[_OptStrFn, _OptStrFn]) -> str | None:
    actions_obj = collect_actions(root)
    if not _is_path_list(actions_obj):
        return None
    entries = list(map(functools.partial(_read_workflow_entry, root), actions_obj))
    for entry in entries:
        if (err := _check_composite_action_entry(root, entry, load_pyyaml, ci_checks)) is not None:
            return err
    return None


def load_and_check_workflows(root: Path, workflows: list[Path], load_pyyaml: _LoadYamlFn, ci_checks: tuple[_OptStrFn, _OptStrFn]) -> tuple[dict[str, bytes], str | None]:
    raw_by_rel: dict[str, bytes] = {}
    for rel, raw, text, read_err in map(functools.partial(_read_workflow_entry, root), workflows):
        err = read_err or check_workflow_yaml_hygiene(text, rel, root, load_pyyaml, ci_checks)
        if err:
            return raw_by_rel, err
        raw_by_rel[rel] = raw
    return raw_by_rel, None
