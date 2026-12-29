"""Adversarial evasion red-team suite for frontend/scripts/check-ts-shape.mjs."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "frontend" / "scripts" / "check-ts-shape.mjs"


def _run_shape(root: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["NODE_PATH"] = str(REPO / "frontend" / "node_modules")
    return subprocess.run(
        ["node", str(SCRIPT), "--root", str(root), *extra_args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )


def _write(base: Path, rel: str, text: str) -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


_HIGH_CCN_BODY = "return (a || b || c || d || e || f || g || h || i) ? 1 : 0;"


@pytest.mark.parametrize(
    "case_id, rel, code, expected",
    [
        ("mts_directive", "frontend/src/a.mts", "// @ts-nocheck\nexport const x = 1;\n", "suppression directive"),
        ("eslint_disable", "frontend/src/a.ts", "// eslint-disable-next-line\nexport const x = 1;\n", "suppression directive"),
        ("biome_ignore", "frontend/src/a.ts", "// biome-ignore lint/suspicious/noExplicitAny\nexport const x = 1;\n", "suppression directive"),
        ("oxlint_disable", "frontend/src/a.ts", "// oxlint-disable\nexport const x = 1;\n", "suppression directive"),
        ("any_keyword", "frontend/src/a.ts", "export const x: any = 1;\n", "'any' type"),
        ("angle_cast", "frontend/src/a.ts", "export const x = <any>1;\n", "angle-bracket assertion"),
        ("double_unknown_cast", "frontend/src/a.ts", "export const x = (1 as unknown) as string;\n", "as unknown as"),
        ("non_null", "frontend/src/a.ts", "export function f(x?: string) { return x!.length; }\n", "non-null assertion"),
        ("getter_ccn", "frontend/src/a.ts", f"class C {{ get v() {{ const a=1,b=1,c=1,d=1,e=1,f=1,g=1,h=1,i=1; {_HIGH_CCN_BODY} }} }}\n", "ccn="),
        ("setter_ccn", "frontend/src/a.ts", f"class C {{ set v(a: number) {{ const b=1,c=1,d=1,e=1,f=1,g=1,h=1,i=1; {_HIGH_CCN_BODY} }} }}\n", "ccn="),
        ("ctor_ccn", "frontend/src/a.ts", f"class C {{ constructor(a: number) {{ const b=1,c=1,d=1,e=1,f=1,g=1,h=1,i=1; {_HIGH_CCN_BODY} }} }}\n", "ccn="),
        ("static_block_ccn", "frontend/src/a.ts", "class C { static { const a=1,b=1,c=1,d=1,e=1,f=1,g=1,h=1,i=1; if (a||b||c||d||e||f||g||h||i) console.log(a); } }\n", "ccn="),
        ("default_param_ccn", "frontend/src/a.ts", "export function f(x = (1||2||3||4||5||6||7||8||9)) { return x; }\n", "ccn="),
        ("prop_init_ccn", "frontend/src/a.ts", "class C { v = 1||2||3||4||5||6||7||8||9; }\n", "ccn="),
        ("logical_assign_ccn", "frontend/src/a.ts", "export function f(a: number) { a ||= 1; a &&= 2; a ??= 3; a ||= 4; a &&= 5; a ??= 6; a ||= 7; a &&= 8; return a; }\n", "ccn="),
        ("deep_nesting", "frontend/src/a.ts", "export function f(a: boolean) { if (a) { if (a) { if (a) { if (a) return 1; } } } return 0; }\n", "nesting=4"),
    ],
)
def test_check_ts_shape_kills_evasions(tmp_path: Path, case_id: str, rel: str, code: str, expected: str) -> None:
    root = tmp_path / case_id
    _write(root, rel, code)
    proc = _run_shape(root)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, f"{case_id}: expected failure, got:\n{out}"
    assert expected in out, f"{case_id}: missing {expected!r} in:\n{out}"


def test_check_ts_shape_rejects_bad_max_ccn_and_symlink(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    _write(clean, "frontend/src/ok.ts", "export function ok(a: number): number { return a + 1; }\n")
    assert _run_shape(clean).returncode == 0
    assert _run_shape(clean, "--max-ccn", "NaN").returncode != 0
    assert _run_shape(clean, "--max-ccn", "0").returncode != 0

    sym_root = tmp_path / "sym"
    target = _write(sym_root, "outside.ts", "export const x = 1;\n")
    link = sym_root / "frontend" / "src" / "link.ts"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    proc = _run_shape(sym_root)
    assert proc.returncode == 1 and "forbidden symlink" in (proc.stdout + proc.stderr)


def test_check_ts_shape_passes_clean_head() -> None:
    proc = _run_shape(REPO)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "TS_SHAPE_PASSED" in proc.stdout
