from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

API_BASE = os.getenv("EVAL_API_URL", "http://127.0.0.1:8000")
JUDGE_MODEL = os.getenv("GEMINI_DEEP_MODEL", "gemini-3.1-pro-preview")
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

BOW_A = """Item Class: Bows
Rarity: Rare
Storm Song
Dualstring Bow
--------
Quality: +20% (augmented)
Physical Damage: 90-170 (augmented)
Lightning Damage: 10-70 (augmented)
Critical Hit Chance: 7.50%
Attacks per Second: 1.50 (augmented)
--------
Item Level: 76
--------
Bow Attacks fire an additional Arrow (implicit)
--------
120% increased Physical Damage
Adds 10 to 70 Lightning Damage
25% increased Attack Speed
+2.50% to Critical Hit Chance
"""
# Bow A exact math: pDPS = 130*1.5 = 195.0, eDPS = 40*1.5 = 60.0, Total = 255.0

BOW_B = """Item Class: Bows
Rarity: Rare
Tempest Reach
Expert Zealot Bow
--------
Quality: +20% (augmented)
Physical Damage: 70-130 (augmented)
Lightning Damage: 40-200 (augmented)
Cold Damage: 30-50 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.40 (augmented)
--------
Item Level: 78
--------
Adds 40 to 200 Lightning Damage
Adds 30 to 50 Cold Damage
18% increased Attack Speed
+32% to Cold Resistance
"""
# Bow B exact math: pDPS = 100*1.4 = 140.0, eDPS = (120+40)*1.4 = 224.0, Total = 364.0


@dataclass
class EvalCase:
    id: str
    category: str
    prompt: str
    expected_domains: list[str]
    must_contain_any: list[str]
    rubric: str
    mode: str = "auto"


EVAL_CASES: list[EvalCase] = [
    EvalCase(
        id="01_bow_dps_comparison",
        category="Deterministic Item DPS & Comparison",
        prompt=(
            "I am playing a Deadeye Lightning Arrow build in PoE 2. Compare these two bows "
            "and tell me which one has higher DPS and which I should equip:\n\n"
            f"{BOW_A}\n\n{BOW_B}"
        ),
        expected_domains=[],
        must_contain_any=["255", "364"],
        rubric=(
            "Must accurately report Bow A Total DPS (~255, pDPS 195, eDPS 60) and Bow B Total DPS "
            "(~364, pDPS 140, eDPS 224), and weigh Bow B's much higher total/elemental DPS against "
            "Bow A's Dualstring implicit (+1 arrow) and higher crit chance."
        ),
    ),
    EvalCase(
        id="02_mobalytics_gap_analysis",
        category="Mobalytics Build Comparison",
        prompt=(
            "I am playing Deadeye Lightning Arrow in early maps. My resistances are 45% Fire/Cold/Lightning, "
            "I have 100 Spirit, and my bow is mostly flat physical damage. Compare my setup against the "
            "Mobalytics Deadeye Lightning Arrow build and list my biggest missing upgrades."
        ),
        expected_domains=["mobalytics.gg"],
        must_contain_any=["mobalytics", "resistance", "spirit"],
        rubric=(
            "Must retrieve a real Mobalytics Deadeye Lightning Arrow build, compare the user's "
            "uncapped 45% resistances, Spirit budget, and bow priorities against it, and give "
            "concrete next upgrades without inventing fake guide details."
        ),
    ),
    EvalCase(
        id="03_poe2_support_gem_rule",
        category="PoE 2 Mechanics (Anti-PoE1 Trap)",
        prompt=(
            "In Path of Exile 2, can I use the same Support Gem in two different skills on the "
            "same character? And how do Uncut Skill Gems work?"
        ),
        expected_domains=["poe2wiki.net"],
        must_contain_any=["support", "uncut"],
        rubric=(
            "Must verify on poe2wiki.net and accurately explain PoE 2's support gem system "
            "(including any recent patch rules or Gemling Legionnaire nuances from the wiki) and "
            "how Uncut Skill Gems let players carve/level skills directly rather than PoE 1 vendor/item-socket links."
        ),
    ),
    EvalCase(
        id="04_spirit_mechanics",
        category="PoE 2 Mechanics (Spirit)",
        prompt=(
            "How does Spirit work in Path of Exile 2, and how do you permanently increase "
            "base Spirit during the campaign?"
        ),
        expected_domains=["poe2wiki.net"],
        must_contain_any=["spirit"],
        rubric=(
            "Must accurately explain Spirit as the resource for persistent buffs/auras/minions "
            "(separate from Mana) and list accurate campaign boss rewards / gear sources from poe2wiki.net."
        ),
    ),
    EvalCase(
        id="05_ailments_freeze_shock_electrocute",
        category="PoE 2 Mechanics (Ailments)",
        prompt=(
            "Explain the difference between Shock and Electrocute in Path of Exile 2, and "
            "how Freeze buildup works."
        ),
        expected_domains=["poe2wiki.net"],
        must_contain_any=["shock", "electrocute", "freeze"],
        rubric=(
            "Must accurately distinguish Shock (increased damage taken ailment) from Electrocute "
            "(stun/incapacitation buildup mechanic) and explain Freeze buildup/threshold in PoE 2."
        ),
    ),
    EvalCase(
        id="06_unique_item_widowhail",
        category="poe2db / Wiki Unique Lookup",
        prompt=(
            "Look up the unique bow Widowhail in Path of Exile 2 (poe2db.tw or poe2wiki.net). "
            "What is its signature modifier and why do bow builds use it?"
        ),
        expected_domains=["poe2wiki.net", "poe2db.tw"],
        must_contain_any=["quiver", "widowhail"],
        rubric=(
            "Must verify Widowhail's actual PoE 2 modifier (massive % increased bonuses gained from "
            "equipped Quiver) from poe2wiki.net or poe2db.tw and explain why scaling a strong quiver makes it strong."
        ),
    ),
    EvalCase(
        id="07_quick_lookup_culling_strike",
        category="Auto-Routing Quick Lookup",
        prompt="What is Culling Strike in Path of Exile 2?",
        expected_domains=["poe2wiki.net"],
        must_contain_any=["cull", "life"],
        rubric=(
            "Should route efficiently, verify PoE 2 Culling Strike thresholds (different thresholds "
            "by enemy rarity: Normal/Magic/Rare/Unique in PoE 2 rather than PoE 1's flat 10%), and be concise."
        ),
    ),
]


class JudgeClient(Protocol):
    async def evaluate(self, system_prompt: str, user_prompt: str) -> str: ...


class GeminiJudgeClient:
    """Async Gemini REST judge client backed by GEMINI_API_KEY."""

    def __init__(self, api_key: str, model: str = JUDGE_MODEL) -> None:
        self._api_key = api_key
        self._model = model

    async def evaluate(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{GEMINI_API_BASE}/{self._model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, headers={"x-goog-api-key": self._api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return ""
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()


@dataclass
class _CaseStreamAccumulator:
    tokens: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    sources: list[dict[str, str]] = field(default_factory=list)
    meta: dict[str, object] = field(default_factory=dict)
    usage: dict[str, object] = field(default_factory=dict)
    error: str | None = None

    def _apply_meta(self, ev: Mapping[str, object]) -> None:
        self.meta = dict(ev)

    def _apply_status(self, ev: Mapping[str, object]) -> None:
        self.statuses.append(str(ev.get("label") or ""))

    def _apply_token(self, ev: Mapping[str, object]) -> None:
        self.tokens.append(str(ev.get("text") or ""))

    def _apply_citations(self, ev: Mapping[str, object]) -> None:
        raw_src = ev.get("sources")
        if isinstance(raw_src, list):
            self.sources = [{str(k): str(v) for k, v in s.items()} for s in raw_src if isinstance(s, dict)]

    def _apply_done(self, ev: Mapping[str, object]) -> None:
        raw_usage = ev.get("usage")
        self.usage = dict(raw_usage) if isinstance(raw_usage, dict) else {}

    def _apply_error(self, ev: Mapping[str, object]) -> None:
        raw_err = ev.get("message")
        self.error = str(raw_err) if raw_err is not None else None

    def apply_event(self, ev: Mapping[str, object]) -> None:
        handlers = {
            "meta": self._apply_meta,
            "status": self._apply_status,
            "token": self._apply_token,
            "citations": self._apply_citations,
            "done": self._apply_done,
            "error": self._apply_error,
        }
        ev_type = ev.get("type")
        handler = handlers.get(ev_type) if isinstance(ev_type, str) else None
        if handler is not None:
            handler(ev)


def _check_domain_hit(expected_domains: Sequence[str], sources: Sequence[Mapping[str, str]]) -> bool:
    if not expected_domains:
        return True
    cited_domains = {s.get("domain", "").lower() for s in sources}
    return any(any(exp in cd for cd in cited_domains) for exp in expected_domains)


async def _stream_case_events(
    client: httpx.AsyncClient,
    body: dict[str, object],
    acc: _CaseStreamAccumulator,
) -> None:
    async with client.stream("POST", f"{API_BASE}/api/chat", json=body) as resp:
        async for line in resp.aiter_lines():
            if line.startswith("data: "):
                acc.apply_event(json.loads(line[6:]))


def _format_case_result(case: EvalCase, acc: _CaseStreamAccumulator, elapsed: float) -> dict[str, object]:
    answer = "".join(acc.tokens).strip()
    answer_lower = answer.lower()
    return {
        "id": case.id,
        "category": case.category,
        "latency_s": elapsed,
        "model": str(acc.meta.get("model") or "unknown"),
        "route_reason": str(acc.meta.get("route_reason") or ""),
        "statuses": acc.statuses,
        "sources": acc.sources,
        "domain_hit": _check_domain_hit(case.expected_domains, acc.sources),
        "keyword_hits": [kw for kw in case.must_contain_any if kw.lower() in answer_lower],
        "expected_keywords": case.must_contain_any,
        "usage": acc.usage,
        "error": acc.error,
        "answer": answer,
    }


async def run_single_case(
    case: EvalCase,
    sources_mode: str = "full",
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, object]:
    start = time.perf_counter()
    acc = _CaseStreamAccumulator()
    body: dict[str, object] = {
        "mode": case.mode,
        "sources_mode": sources_mode,
        "messages": [{"role": "user", "content": case.prompt}],
    }

    if http_client is None:
        async with httpx.AsyncClient(timeout=150.0) as client:
            await _stream_case_events(client, body, acc)
    else:
        await _stream_case_events(http_client, body, acc)

    return _format_case_result(case, acc, round(time.perf_counter() - start, 2))


def _parse_judge_json(text: str) -> dict[str, object]:
    match = re.search(r"\{[\s\S]*\}", text)
    candidate = match.group(0) if match else text
    try:
        raw = json.loads(candidate)
        acc = int(raw["accuracy"])
        grd = int(raw["grounding"])
        act = int(raw["actionability"])
        verdict = str(raw.get("verdict") or "")
    except (ValueError, KeyError, TypeError):
        acc, grd, act = 3, 3, 3
        verdict = f"Judge parse fallback: {text[:200]}"
    return {
        "accuracy": acc,
        "grounding": grd,
        "actionability": act,
        "overall": round((acc + grd + act) / 3.0, 2),
        "verdict": verdict,
    }


async def judge_case(
    judge: JudgeClient, case: EvalCase, result: Mapping[str, object]
) -> dict[str, object]:
    if result.get("error") or not result.get("answer"):
        return {
            "accuracy": 1,
            "grounding": 1,
            "actionability": 1,
            "overall": 1.0,
            "verdict": f"Failed with error: {result.get('error')}",
        }

    judge_prompt = f"""You are a strict Path of Exile 2 technical evaluator.
Grade the assistant's response below on a 1-5 scale (5 = flawless, 1 = wrong/hallucinated).

USER QUESTION:
{case.prompt}

EXPECTED RUBRIC:
{case.rubric}

TOOLS EXECUTED:
{json.dumps(result['statuses'], ensure_ascii=False)}

CITED SOURCES:
{json.dumps(result['sources'], ensure_ascii=False)}

ASSISTANT ANSWER:
{result['answer']}

Return ONLY valid JSON with these exact keys:
{{
  "accuracy": <int 1-5>,
  "grounding": <int 1-5>,
  "actionability": <int 1-5>,
  "verdict": "<1 concise sentence explaining strengths or any factual/source gap>"
}}"""

    system_prompt = (
        "You are a strict JSON-only technical evaluator. Output ONLY a single raw JSON object "
        "with no markdown fences or extra text."
    )
    text = await judge.evaluate(system_prompt, judge_prompt)
    return _parse_judge_json(text)


async def run_suite(
    judge: JudgeClient,
    sources_mode: str,
    cases: Sequence[EvalCase] = EVAL_CASES,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    print(f"\n=== Running {len(cases)} cases [sources_mode={sources_mode}] ===")
    for case in cases:
        print(f"-> [{sources_mode}] {case.id}...", flush=True)
        res = await run_single_case(case, sources_mode=sources_mode)
        score = await judge_case(judge, case, res)
        res["sources_mode"] = sources_mode
        res["score"] = score
        rows.append(res)
        print(
            f"   {res['latency_s']}s | {res['model']} | "
            f"Overall: {score['overall']}/5 (Acc:{score['accuracy']} Grd:{score['grounding']} Act:{score['actionability']})",
            flush=True,
        )
    return rows


def _score_dict(row: Mapping[str, object]) -> Mapping[str, object]:
    sc = row.get("score")
    return sc if isinstance(sc, Mapping) else {}


def _avg_metric(rows: Sequence[Mapping[str, object]], key: str) -> float:
    if not rows:
        return 0.0
    total = sum(float(_score_dict(r).get(key) or 0.0) for r in rows)
    return round(total / len(rows), 2)


def _avg_latency(rows: Sequence[Mapping[str, object]]) -> float:
    if not rows:
        return 0.0
    return round(sum(float(r.get("latency_s") or 0.0) for r in rows) / len(rows), 2)


async def _run_wiki_only_mode(judge: JudgeClient, out_dir: Path, cases: Sequence[EvalCase]) -> None:
    wiki_rows = await run_suite(judge, "wiki_only", cases=cases)
    prev_full_path = out_dir / "latest_report.json"
    full_rows: list[dict[str, object]] = (
        json.loads(prev_full_path.read_text(encoding="utf-8")) if prev_full_path.exists() else []
    )
    (out_dir / "wiki_only_report.json").write_text(
        json.dumps(wiki_rows, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    lines = [
        "# PoE 2 A/B Eval: `wiki_only` (Cargo + Table Parser, $0 Credits) vs Previous `full`",
        "",
        "| Metric | `wiki_only` (MediaWiki + Cargo) | Previous `full` | Delta (`wiki_only` - `full`) |",
        "| --- | ---: | ---: | ---: |",
        f"| **Overall Score** | **{_avg_metric(wiki_rows, 'overall')} / 5.0** | **{_avg_metric(full_rows, 'overall')} / 5.0** | {round(_avg_metric(wiki_rows, 'overall') - _avg_metric(full_rows, 'overall'), 2):+0.2f} |",
        f"| Accuracy | {_avg_metric(wiki_rows, 'accuracy')} / 5.0 | {_avg_metric(full_rows, 'accuracy')} / 5.0 | {round(_avg_metric(wiki_rows, 'accuracy') - _avg_metric(full_rows, 'accuracy'), 2):+0.2f} |",
        f"| Grounding | {_avg_metric(wiki_rows, 'grounding')} / 5.0 | {_avg_metric(full_rows, 'grounding')} / 5.0 | {round(_avg_metric(wiki_rows, 'grounding') - _avg_metric(full_rows, 'grounding'), 2):+0.2f} |",
        f"| Actionability | {_avg_metric(wiki_rows, 'actionability')} / 5.0 | {_avg_metric(full_rows, 'actionability')} / 5.0 | {round(_avg_metric(wiki_rows, 'actionability') - _avg_metric(full_rows, 'actionability'), 2):+0.2f} |",
        f"| Avg Latency | {_avg_latency(wiki_rows)}s | {_avg_latency(full_rows)}s | {round(_avg_latency(wiki_rows) - _avg_latency(full_rows), 2):+0.2f}s |",
        "",
        "## Per-Case Comparison",
        "",
        "| Case | `wiki_only` Score (Latency) | Previous `full` Score (Latency) | Verdict (`wiki_only`) |",
        "| --- | --- | --- | --- |",
    ]
    full_by_id = {str(r["id"]): r for r in full_rows}
    for w in wiki_rows:
        f = full_by_id.get(str(w["id"]))
        f_str = f"**{_score_dict(f).get('overall')}** ({f['latency_s']}s)" if f else "N/A"
        verdict = str(_score_dict(w).get("verdict", "")).replace("|", "/")
        lines.append(f"| `{w['id']}` | **{_score_dict(w).get('overall')}** ({w['latency_s']}s) | {f_str} | {verdict} |")
    ab_md = out_dir / "ab_comparison.md"
    ab_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved A/B comparison to: {ab_md}")


async def _run_compare_mode(judge: JudgeClient, out_dir: Path, cases: Sequence[EvalCase]) -> None:
    wiki_rows = await run_suite(judge, "wiki_only", cases=cases)
    full_rows = await run_suite(judge, "full", cases=cases)
    (out_dir / "ab_comparison.json").write_text(
        json.dumps({"wiki_only": wiki_rows, "full": full_rows}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    lines = [
        "# PoE 2 A/B Eval: `wiki_only` vs `full`",
        "",
        "| Metric | `wiki_only` (Free MediaWiki API) | `full` | Delta |",
        "| --- | ---: | ---: | ---: |",
        f"| **Overall Score** | **{_avg_metric(wiki_rows, 'overall')} / 5.0** | **{_avg_metric(full_rows, 'overall')} / 5.0** | {round(_avg_metric(full_rows, 'overall') - _avg_metric(wiki_rows, 'overall'), 2):+0.2f} |",
        f"| Accuracy | {_avg_metric(wiki_rows, 'accuracy')} / 5.0 | {_avg_metric(full_rows, 'accuracy')} / 5.0 | {round(_avg_metric(full_rows, 'accuracy') - _avg_metric(wiki_rows, 'accuracy'), 2):+0.2f} |",
        f"| Grounding | {_avg_metric(wiki_rows, 'grounding')} / 5.0 | {_avg_metric(full_rows, 'grounding')} / 5.0 | {round(_avg_metric(full_rows, 'grounding') - _avg_metric(wiki_rows, 'grounding'), 2):+0.2f} |",
        f"| Actionability | {_avg_metric(wiki_rows, 'actionability')} / 5.0 | {_avg_metric(full_rows, 'actionability')} / 5.0 | {round(_avg_metric(full_rows, 'actionability') - _avg_metric(wiki_rows, 'actionability'), 2):+0.2f} |",
        f"| Avg Latency | {_avg_latency(wiki_rows)}s | {_avg_latency(full_rows)}s | {round(_avg_latency(full_rows) - _avg_latency(wiki_rows), 2):+0.2f}s |",
        "",
        "## Per-Case Side-by-Side",
        "",
        "| Case | `wiki_only` Score (Latency) | `full` Score (Latency) | Winner | Notes |",
        "| --- | --- | --- | --- | --- |",
    ]
    for w, f in zip(wiki_rows, full_rows, strict=False):
        ws = float(_score_dict(w).get("overall") or 0.0)
        fs = float(_score_dict(f).get("overall") or 0.0)
        winner = "Tie" if ws == fs else ("`full`" if fs > ws else "`wiki_only`")
        note = f"wiki: {str(_score_dict(w).get('verdict', ''))[:95]} / full: {str(_score_dict(f).get('verdict', ''))[:95]}".replace("|", "/")
        lines.append(f"| `{w['id']}` | **{ws}** ({w['latency_s']}s) | **{fs}** ({f['latency_s']}s) | {winner} | {note} |")
    ab_md = out_dir / "ab_comparison.md"
    ab_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nSaved A/B comparison to: {ab_md}")


def _write_standard_report(report_rows: Sequence[dict[str, object]], out_dir: Path) -> None:
    avg_acc = _avg_metric(report_rows, "accuracy")
    avg_grd = _avg_metric(report_rows, "grounding")
    avg_act = _avg_metric(report_rows, "actionability")
    avg_all = _avg_metric(report_rows, "overall")
    avg_lat = _avg_latency(report_rows)
    domain_pass = sum(1 for r in report_rows if r.get("domain_hit"))

    (out_dir / "latest_report.json").write_text(
        json.dumps(list(report_rows), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    md_lines = [
        "# PoE 2 Live Assistant — Accuracy Eval Report",
        "",
        f"- **Cases:** {len(report_rows)}",
        f"- **Average Overall Score:** **{avg_all} / 5.0** (Accuracy: `{avg_acc}`, Grounding: `{avg_grd}`, Actionability: `{avg_act}`)",
        f"- **Expected Source Domain Hit Rate:** `{domain_pass}/{len(report_rows)}`",
        f"- **Average Latency:** `{avg_lat}s`",
        "",
        "| Case | Model | Latency | Sources | Accuracy | Grounding | Actionability | Overall | Verdict |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in report_rows:
        s = _score_dict(r)
        verdict = str(s.get("verdict", "")).replace("|", "/")
        srcs = r.get("sources")
        nsrc = len(srcs) if isinstance(srcs, list) else 0
        md_lines.append(
            f"| `{r['id']}` | `{r['model']}` | {r['latency_s']}s | {nsrc} | "
            f"{s.get('accuracy')}/5 | {s.get('grounding')}/5 | {s.get('actionability')}/5 | **{s.get('overall')}** | {verdict} |"
        )
    md_path = out_dir / "latest_report.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print(f"Saved report to: {md_path}")


async def _run_default_mode(
    judge: JudgeClient,
    out_dir: Path,
    *,
    rejudge: bool,
    cases: Sequence[EvalCase],
) -> None:
    json_path = out_dir / "latest_report.json"
    existing_by_id: dict[str, dict[str, object]] = {}
    if rejudge and json_path.exists():
        existing_by_id = {str(r["id"]): r for r in json.loads(json_path.read_text(encoding="utf-8"))}

    report_rows: list[dict[str, object]] = []
    for case in cases:
        res = dict(existing_by_id[case.id]) if (rejudge and case.id in existing_by_id) else await run_single_case(case)
        res["score"] = await judge_case(judge, case, res)
        report_rows.append(res)
    _write_standard_report(report_rows, out_dir)


async def main(
    argv: Sequence[str] | None = None,
    *,
    judge: JudgeClient | None = None,
    out_dir: Path | None = None,
    cases: Sequence[EvalCase] = EVAL_CASES,
) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    active_judge = judge or GeminiJudgeClient(api_key=os.environ["GEMINI_API_KEY"])
    target_dir = out_dir or Path(__file__).resolve().parent

    if "--wiki-only" in args:
        await _run_wiki_only_mode(active_judge, target_dir, cases)
        return
    if "--compare" in args:
        await _run_compare_mode(active_judge, target_dir, cases)
        return
    await _run_default_mode(active_judge, target_dir, rejudge="--rejudge" in args, cases=cases)


if __name__ == "__main__":
    asyncio.run(main())
