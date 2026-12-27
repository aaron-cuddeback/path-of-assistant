"use client";

import { type ReactNode } from "react";
import { GitBranch, Loader2, Minus, Plus, TriangleAlert, X } from "lucide-react";
import {
  type PassivePlan,
  type PassivePlanNode,
  type PassiveRespecOptions,
  type RespecGoal,
  type RespecMode,
} from "@/lib/api";
import { type TranslationKey, useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { WEAPON_SET_COLORS } from "@/lib/passiveTreeLookup";
import { type PassiveRespecError, type PassiveRespecState } from "@/lib/usePassiveRespec";

const MAX_POINTS = 15;
const MODES: [RespecMode, TranslationKey][] = [
  ["respec", "respec.mode_respec"],
  ["next", "respec.mode_next"],
];
const GOALS: [RespecGoal, TranslationKey][] = [
  ["no_loss", "respec.goal_no_loss"],
  ["dps", "respec.goal_dps"],
  ["ehp", "respec.goal_ehp"],
];
const ERRORS: Record<string, TranslationKey> = {
  no_build: "respec.err_no_build",
  not_pob2_build: "respec.err_not_pob2",
  no_pob2_snapshot: "respec.err_no_snapshot",
  pob2_not_installed: "respec.err_not_installed",
  no_dps: "respec.err_no_dps",
  wrong_weapon_set: "respec.err_wrong_set",
};

const selectClass =
  "rounded border border-[#3a1e20] bg-[#160d10] px-2 py-1 text-xs text-[#f3e9dc] outline-none focus:border-[#dfba78]";

function isRespecGoal(val: string): val is RespecGoal {
  return GOALS.some(([goal]) => goal === val);
}

function useNumbers() {
  const { lang } = useI18n();
  return {
    number: (value: number, digits = 0) => value.toLocaleString(lang, { maximumFractionDigits: digits }),
    percent: (value: number) =>
      `${value > 0 ? "+" : ""}${value.toLocaleString(lang, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}%`,
  };
}

function tone(change: number): string {
  if (change > 0) return "text-emerald-300";
  return change < 0 ? "text-rose-300" : "text-[#9c8985]";
}

/** "DPS +4.20% · EHP 0.00%", as shown with a chat answer. */
export function PassivePlanSummary({ plan, onShow }: { plan: PassivePlan; onShow: (plan: PassivePlan) => void }) {
  const { t } = useI18n();
  const { percent } = useNumbers();
  return (
    <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-md border border-[#3a1e20] bg-[#120a0c] px-3 py-2 text-xs text-[#dfd8cf]">
      {plan.remove.length > 0 && (
        <span className="text-rose-200">{t("respec.refund", { count: plan.remove.length })}</span>
      )}
      {plan.add.length > 0 && (
        <span className="text-emerald-200">
          {t("respec.legend_take")} ({plan.add.length})
        </span>
      )}
      <span>
        DPS <b className={tone(plan.dps_pct)}>{percent(plan.dps_pct)}</b>
      </span>
      <span>
        EHP <b className={tone(plan.ehp_pct)}>{percent(plan.ehp_pct)}</b>
      </span>
      <button
        type="button"
        onClick={() => onShow(plan)}
        className="ml-auto inline-flex items-center gap-1.5 rounded border border-[#b58a42]/80 bg-[#24170c] px-2.5 py-1 font-semibold text-[#f2d291] transition hover:border-[#ebd094] hover:text-[#fff0c9]"
      >
        <GitBranch className="h-3.5 w-3.5" />
        {t("respec.show")}
      </button>
    </div>
  );
}

function NodeList({ title, nodes, added }: { title: string; nodes: PassivePlanNode[]; added: boolean }) {
  const { t } = useI18n();
  const { locName, locStat } = useLocalizedGameTexts(
    nodes.map((node) => node.name),
    nodes.flatMap((node) => node.stats)
  );
  if (nodes.length === 0) return null;
  const badgeCls = added ? "bg-emerald-400 text-emerald-950" : "bg-rose-400 text-rose-950";
  return (
    <div className="min-w-0">
      <h4 className={`mb-1 text-[11px] font-semibold ${added ? "text-emerald-300" : "text-rose-300"}`}>{title}</h4>
      <ol className="space-y-1">
        {nodes.map((node) => (
          <li key={node.id} className="flex gap-2 text-xs leading-snug text-[#dfd8cf]">
            <span
              className={`mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[10px] font-bold ${badgeCls}`}
            >
              {added ? node.step : "×"}
            </span>
            <span className="min-w-0">
              <span className="font-medium text-[#f3e9dc]">{locName(node.name)}</span>
              {node.weapon_set > 0 && (
                <span className="ml-1.5 text-[10px]" style={{ color: WEAPON_SET_COLORS[node.weapon_set] }}>
                  {t("respec.set", { n: node.weapon_set })}
                </span>
              )}
              {node.stats.length > 0 && (
                <span className="block text-[10.5px] text-[#9c8985]">{node.stats.map(locStat).join(" · ")}</span>
              )}
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function Note({ children, warn = false }: { children: ReactNode; warn?: boolean }) {
  return (
    <p className={`flex gap-1.5 text-[11px] leading-snug ${warn ? "text-amber-200" : "text-[#9c8985]"}`}>
      {warn && <TriangleAlert className="mt-px h-3.5 w-3.5 shrink-0" />}
      <span>{children}</span>
    </p>
  );
}

const isEmptyPlan = (plan: PassivePlan) => plan.remove.length === 0 && plan.add.length === 0;

function PlanHeadline({ plan, stale, onDismiss }: { plan: PassivePlan; stale: boolean; onDismiss: () => void }) {
  const { t } = useI18n();
  const { number, percent } = useNumbers();
  const { locName } = useLocalizedGameTexts(plan.main_skill ? [plan.main_skill] : [], []);
  const customMain = Boolean(plan.main_skill && plan.dps_stat !== "FullDPS");
  const dpsLabel = customMain && plan.main_skill ? `DPS (${locName(plan.main_skill)})` : "DPS";
  const rows = [
    [dpsLabel, "dps", plan.dps_pct],
    ["EHP", "ehp", plan.ehp_pct],
  ] as const;

  return (
    <div className="mt-3 flex items-start gap-3 border-t border-[#2c1517] pt-2.5">
      <div className="min-w-0 flex-1 space-y-1">
        {stale && <Note warn>{t("respec.stale")}</Note>}
        {isEmptyPlan(plan) ? (
          <p className="text-xs text-[#dfd8cf]">{t("respec.nothing")}</p>
        ) : (
          <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm text-[#dfd8cf]">
            {rows.map(([label, key, pct]) => (
              <span key={key}>
                {label}: {number(plan.before[key])} → <b className="text-[#f3e9dc]">{number(plan.after[key])}</b>{" "}
                <b className={tone(pct)}>{percent(pct)}</b>
              </span>
            ))}
          </div>
        )}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        className="shrink-0 rounded p-1 text-[#9c8985] transition hover:bg-[#241214] hover:text-[#f3e9dc]"
        title={t("respec.dismiss")}
        aria-label={t("respec.dismiss")}
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  );
}

function PlanStatChangeLines({ changes }: { changes: PassivePlan["changes"] }) {
  const { t } = useI18n();
  const { number } = useNumbers();
  const groups = [
    { title: t("respec.lower"), color: "text-rose-300", rows: changes.filter((c) => !c.better) },
    { title: t("respec.higher"), color: "text-emerald-300", rows: changes.filter((c) => c.better) },
  ];
  return (
    <>
      {groups.map(({ title, color, rows }) => {
        if (rows.length === 0) return null;
        const summary = rows
          .map((c) => {
            const unit = c.percent ? "%" : "";
            return `${c.label} ${number(c.before, 2)}${unit} → ${number(c.after, 2)}${unit}`;
          })
          .join(" · ");
        return (
          <p key={title} className="text-[11px] leading-relaxed text-[#b8a5a1]">
            <b className={color}>{title}:</b> {summary}
          </p>
        );
      })}
    </>
  );
}

function PlanKeptRespecNotes({
  plan,
  keptConditionOff,
  keptForRage,
  rage,
  locName,
}: {
  plan: PassivePlan;
  keptConditionOff: string[];
  keptForRage: string[];
  rage?: { now: number; maximum: number };
  locName: (s: string) => string;
}) {
  const { t } = useI18n();
  const { number } = useNumbers();
  if (plan.mode !== "respec") return null;
  return (
    <>
      {plan.kept_not_calculated.length > 0 && (
        <Note>{t("respec.kept", { names: plan.kept_not_calculated.map(locName).join(", ") })}</Note>
      )}
      {keptConditionOff.length > 0 && (
        <Note>{t("respec.kept_condition", { names: keptConditionOff.map(locName).join(", ") })}</Note>
      )}
      {rage && (
        <Note>
          {t("respec.kept_rage", {
            now: number(rage.now),
            maximum: number(rage.maximum),
            names: keptForRage.map(locName).join(", "),
          })}
        </Note>
      )}
    </>
  );
}

function PlanWarningAndSetNotes({
  plan,
  locName,
}: {
  plan: PassivePlan;
  locName: (s: string) => string;
}) {
  const { t } = useI18n();
  const { number } = useNumbers();
  const names = (nodes: PassivePlanNode[]) => nodes.map((n) => locName(n.name)).join(", ");
  const noEffect = plan.remove.filter((n) => n.no_effect);
  const notCalculated = plan.add.filter((n) => n.not_calculated);
  const showPointsLeft = !isEmptyPlan(plan) && plan.points_left > 0;
  return (
    <>
      {plan.other_sets.map((set) => (
        <Note key={set.weapon_set}>
          {t("respec.set", { n: set.weapon_set })}: DPS {number(set.before.dps)} → {number(set.after.dps)} · EHP{" "}
          {number(set.before.ehp)} → {number(set.after.ehp)}
        </Note>
      ))}
      {noEffect.length > 0 && <Note warn>{t("respec.no_effect", { names: names(noEffect) })}</Note>}
      {notCalculated.length > 0 && <Note warn>{t("respec.not_calculated", { names: names(notCalculated) })}</Note>}
      {showPointsLeft && <Note>{t("respec.points_left", { count: plan.points_left })}</Note>}
    </>
  );
}

/** What to refund and take, what else changes, and how far to trust it. Shown below the tree. */
export function PassivePlanDetails({ plan }: { plan: PassivePlan }) {
  const { t } = useI18n();
  const kept = plan.kept_condition_off ?? [];
  const keptConditionOff = kept.filter((n) => !n.rage_below_maximum).map((n) => n.name);
  const keptForRage = kept.filter((n) => n.rage_below_maximum).map((n) => n.name);
  const rage = kept.find((n) => n.rage_below_maximum)?.rage_below_maximum;
  const allNames = [...plan.remove, ...plan.add]
    .map((n) => n.name)
    .concat(plan.kept_not_calculated, keptConditionOff, keptForRage);
  const { locName } = useLocalizedGameTexts(allNames, []);

  return (
    <section className="space-y-3 rounded-xl border border-[#2c1517] bg-[#0c0708] px-3.5 py-3">
      {!isEmptyPlan(plan) && (
        <div className="grid gap-4 sm:grid-cols-2">
          <NodeList title={t("respec.refund", { count: plan.remove.length })} nodes={plan.remove} added={false} />
          <NodeList title={t("respec.take", { count: plan.add.length })} nodes={plan.add} added />
        </div>
      )}
      <PlanStatChangeLines changes={plan.changes} />
      <div className="space-y-1">
        <PlanWarningAndSetNotes plan={plan} locName={locName} />
        <PlanKeptRespecNotes
          plan={plan}
          keptConditionOff={keptConditionOff}
          keptForRage={keptForRage}
          rage={rage}
          locName={locName}
        />
        {!plan.search_complete && <Note>{t("respec.incomplete")}</Note>}
        <Note>{t("respec.best_found")}</Note>
      </div>
    </section>
  );
}

function formatRespecError(error: PassiveRespecError, t: (key: TranslationKey) => string): string {
  const key = ERRORS[error.code];
  if (key) return t(key);
  return error.message ? `${t("respec.err_failed")} (${error.message})` : t("respec.err_failed");
}

function WeaponScopeField({
  options,
  activeWeaponSet,
  onPatch,
}: {
  options: PassiveRespecOptions;
  activeWeaponSet: number;
  onPatch: (change: Partial<PassiveRespecOptions>) => void;
}) {
  const { t } = useI18n();
  const isRespec = options.mode === "respec";
  return (
    <label className="flex items-center gap-1.5">
      {t("respec.scope")}
      <select
        className={selectClass}
        value={options.weapon_set ?? ""}
        onChange={(e) => onPatch({ weapon_set: e.target.value === "" ? null : Number(e.target.value) })}
      >
        <option value="">{isRespec ? t("respec.scope_all", { n: activeWeaponSet }) : t("respec.shared")}</option>
        {isRespec && <option value={0}>{t("respec.shared")}</option>}
        <option value={activeWeaponSet}>{t("respec.set", { n: activeWeaponSet })}</option>
      </select>
    </label>
  );
}

function RespecFormControls({
  options,
  activeWeaponSet,
  running,
  onPatch,
}: {
  options: PassiveRespecOptions;
  activeWeaponSet: number;
  running: boolean;
  onPatch: (change: Partial<PassiveRespecOptions>) => void;
}) {
  const { t } = useI18n();
  const setPoints = (pts: number) => onPatch({ points: Math.min(MAX_POINTS, Math.max(1, pts)) });
  return (
    <>
      <div className="flex overflow-hidden rounded border border-[#3a1e20]">
        {MODES.map(([mode, label]) => (
          <button
            key={mode}
            type="button"
            aria-pressed={options.mode === mode}
            onClick={() => onPatch({ mode, weapon_set: null })}
            className={`px-2.5 py-1 transition ${
              options.mode === mode ? "bg-[#24170c] font-semibold text-[#f3dca4]" : "bg-[#11090a] hover:text-[#dfd8cf]"
            }`}
          >
            {t(label)}
          </button>
        ))}
      </div>
      <label className="flex items-center gap-1.5">
        {t("respec.goal")}
        <select
          className={selectClass}
          value={options.goal}
          onChange={(e) => {
            if (isRespecGoal(e.target.value)) onPatch({ goal: e.target.value });
          }}
        >
          {GOALS.map(([goal, label]) => (
            <option key={goal} value={goal}>
              {t(label)}
            </option>
          ))}
        </select>
      </label>
      <div className="flex items-center gap-1.5">
        <span id="respec-points">{t("respec.points")}</span>
        <button type="button" aria-label="-1" onClick={() => setPoints(options.points - 1)} className={selectClass}>
          <Minus className="h-3 w-3" />
        </button>
        <output aria-labelledby="respec-points" className="w-5 text-center font-semibold text-[#f3e9dc]">
          {options.points}
        </output>
        <button type="button" aria-label="+1" onClick={() => setPoints(options.points + 1)} className={selectClass}>
          <Plus className="h-3 w-3" />
        </button>
      </div>
      <WeaponScopeField options={options} activeWeaponSet={activeWeaponSet} onPatch={onPatch} />
      <button
        type="submit"
        disabled={running}
        className="inline-flex items-center gap-1.5 rounded border border-[#b58a42]/80 bg-[#24170c] px-3 py-1 font-semibold text-[#f2d291] transition hover:border-[#ebd094] hover:text-[#fff0c9] disabled:cursor-wait disabled:opacity-70"
      >
        {running && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
        {running ? t("respec.running") : t("respec.run")}
      </button>
    </>
  );
}

interface PassiveRespecPanelProps {
  respec: PassiveRespecState;
  activeWeaponSet: number;
  /** The plan was calculated for another version of the loaded build */
  stale: boolean;
}

export default function PassiveRespecPanel({ respec, activeWeaponSet, stale }: PassiveRespecPanelProps) {
  const { t } = useI18n();
  const { options, setOptions, running, error, plan } = respec;
  const patch = (change: Partial<PassiveRespecOptions>) => setOptions((prev) => ({ ...prev, ...change }));

  return (
    <section aria-label={t("respec.title")} className="rounded-xl border border-[#2c1517] bg-[#0c0708] px-3.5 py-3">
      <form
        className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-[#b8a5a1]"
        onSubmit={(e) => {
          e.preventDefault();
          void respec.run();
        }}
      >
        <h3 className="font-display text-sm font-semibold text-[#f3dca4]">{t("respec.title")}</h3>
        <RespecFormControls
          options={options}
          activeWeaponSet={activeWeaponSet}
          running={running}
          onPatch={patch}
        />
      </form>
      {!plan && !error && (
        <p className="mt-2 text-[11px] text-[#9c8985]">
          {t(options.mode === "respec" ? "respec.hint_respec" : "respec.hint_next")}
        </p>
      )}
      {error && (
        <p role="alert" className="mt-2 text-xs text-rose-200">
          {formatRespecError(error, t)}
        </p>
      )}
      {plan && <PlanHeadline plan={plan} stale={stale} onDismiss={respec.dismiss} />}
    </section>
  );
}
