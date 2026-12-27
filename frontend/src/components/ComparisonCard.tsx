"use client";

import { AlertTriangle, CheckCircle2, Loader2, Shield, Sparkles, Trash2 } from "lucide-react";
import { type OverlayComparisonResult } from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { type MessageKey, statLabel } from "@/lib/translate";
import { RuneSocketPip } from "./ItemHoverCard";
import ItemValueSection from "./ItemValueSection";

interface ComparisonCardProps {
  comparison: OverlayComparisonResult;
  /** The copied text of the item. */
  rawText: string;
  /** The background translation never reported back. */
  pendingTimedOut: boolean;
  isEquipping: boolean;
  equipError: string;
  onSelectSlot: (slot: string) => void;
  onClear?: () => void;
  onEquip: () => void;
  onAskAI: () => void;
  askAIDisabled?: boolean;
}

const RARITY_CLASS_MAP: Record<string, string> = {
  unique: "text-[#e08245]",
  rare: "text-[#f2d079]",
  magic: "text-[#8ea6ff]",
};

function rarityTextClass(rarity?: string | null): string {
  return RARITY_CLASS_MAP[(rarity || "").toLowerCase()] ?? "text-[#e6dfd7]";
}

const VERDICT_STYLE_MAP: Record<
  OverlayComparisonResult["verdict"],
  { label: MessageKey; cls: string }
> = {
  upgrade: {
    label: "cmp.upgrade",
    cls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-300",
  },
  downgrade: {
    label: "cmp.downgrade",
    cls: "border-rose-500/45 bg-rose-500/15 text-rose-300",
  },
  sidegrade: {
    label: "cmp.sidegrade",
    cls: "border-[#dfba78]/45 bg-[#dfba78]/15 text-[#f2d291]",
  },
  inspect: {
    label: "cmp.inspect",
    cls: "border-zinc-500/40 bg-zinc-500/15 text-zinc-200",
  },
};

function verdictStyle(verdict: OverlayComparisonResult["verdict"]) {
  return VERDICT_STYLE_MAP[verdict] ?? VERDICT_STYLE_MAP.inspect;
}

function deltaBadgeTone(val: number): string {
  if (val > 0) return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  if (val < 0) return "border-rose-500/40 bg-rose-500/15 text-rose-300";
  return "border-zinc-600/40 bg-zinc-700/20 text-zinc-300";
}

function ComparisonTopBar({
  comparison,
  itemOnly,
  slotLabel,
  onSelectSlot,
  onClear,
}: {
  comparison: OverlayComparisonResult;
  itemOnly: boolean;
  slotLabel: string;
  onSelectSlot: (slot: string) => void;
  onClear?: () => void;
}) {
  const { lang, t, ts } = useI18n();
  const vStyle = verdictStyle(comparison.verdict);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className={itemOnly ? "hidden" : "flex items-center gap-2"}>
        <span
          className={`rounded border px-2 py-0.5 font-mono text-[11px] font-bold tracking-wider ${vStyle.cls}`}
        >
          {t(vStyle.label).toLocaleUpperCase(lang)}
        </span>
        <span className="text-[11px] text-[#a69590]">{t("cmp.versus", { slot: slotLabel })}</span>
      </div>

      <div className="ml-auto flex items-center gap-1">
        {comparison.available_slots.length > 1 &&
          comparison.available_slots.map((s) => (
            <button
              key={s.slot}
              type="button"
              onClick={() => onSelectSlot(s.slot)}
              className={`rounded px-1.5 py-0.5 text-[10.5px] font-medium transition ${
                comparison.matched_slot === s.slot
                  ? "border border-[#dfba78]/60 bg-[#241612] text-[#dfba78]"
                  : "border border-[#2f1c1e] bg-[#120a0b] text-[#9b8984] hover:text-[#efe6da]"
              }`}
            >
              {ts(s.label)}
            </button>
          ))}
        {onClear && (
          <button
            type="button"
            onClick={onClear}
            title={t("cmp.clear_tip")}
            className="inline-flex items-center gap-1 rounded border border-[#3a2224] bg-[#140a0b] px-1.5 py-0.5 text-[10.5px] text-[#b49f99] transition hover:border-rose-500/50 hover:text-rose-200"
          >
            <Trash2 className="h-3 w-3" />
            {t("common.clear")}
          </button>
        )}
      </div>
    </div>
  );
}

function CandidateSocketsStrip({
  candRuneMods,
  sockets,
  locStat,
}: {
  candRuneMods: string[];
  sockets: number | undefined;
  locStat: (s: string) => string;
}) {
  const { t } = useI18n();
  const candFilled = candRuneMods.length;
  const candSockets = Math.max(sockets ?? 0, candFilled);
  if (candSockets <= 0) return null;
  const candEmpty = Math.max(0, candSockets - candFilled);
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-[#261416] pt-1.5 text-[11px]">
      <span className="inline-flex items-center gap-1">
        {Array.from({ length: Math.min(candSockets, 4) }).map((_, idx) => {
          const filled = idx < candFilled;
          return (
            <RuneSocketPip
              key={idx}
              rune={filled ? locStat(candRuneMods[idx]) : undefined}
              accentOf={filled ? candRuneMods[idx] : undefined}
              filled={filled}
              size="xs"
            />
          );
        })}
      </span>
      {candRuneMods.length > 0 && (
        <span className="text-[#d6b7ef]">{candRuneMods.map(locStat).join(" · ")}</span>
      )}
      {candEmpty > 0 && (
        <span className="text-[#8f7c77]">
          {candEmpty === 1 ? t("item.empty_socket") : t("item.empty_sockets", { count: candEmpty })}
        </span>
      )}
    </div>
  );
}

function equippedSocketPipSpec(
  idx: number,
  eqFilled: number,
  eqRunes: string[],
  context: { eqRuneMods: string[]; locName: (s: string) => string; locStat: (s: string) => string }
) {
  if (idx >= eqFilled) return { filled: false, runeText: undefined, accent: undefined };
  const rawRune = eqRunes[idx] ?? "";
  const rawMod = context.eqRuneMods[idx] ?? "";
  const runeText = rawRune ? context.locName(rawRune) : context.locStat(rawMod);
  const accent = rawRune ? rawRune : rawMod;
  return { filled: true, runeText, accent };
}

function EquippedItemStrip({
  equipped,
  locName,
  locStat,
}: {
  equipped: NonNullable<OverlayComparisonResult["equipped"]>;
  locName: (s: string) => string;
  locStat: (s: string) => string;
}) {
  const { t, ts } = useI18n();
  const eqRunes = equipped.runes ?? [];
  const eqRuneMods = equipped.rune_mods ?? [];
  const eqFilled = eqRunes.length > 0 ? eqRunes.length : eqRuneMods.length;
  const eqSockets = Math.max(equipped.sockets ?? 0, eqFilled);
  const joinedRunes = eqRunes.map(locName).join(", ");
  const socketTitle = joinedRunes ? joinedRunes : t("item.sockets");

  return (
    <div className="mt-2 flex items-center justify-between gap-2 border-t border-[#261416] pt-1.5 text-[11px] text-[#8f7c77]">
      <span className="truncate">
        {ts("Equipped")}: <span className="text-[#d6c9bf]">{locName(equipped.name ?? "")}</span>
      </span>
      {eqSockets > 0 && (
        <span className="inline-flex shrink-0 items-center gap-1" title={socketTitle}>
          {Array.from({ length: Math.min(eqSockets, 4) }).map((_, idx) => {
            const spec = equippedSocketPipSpec(idx, eqFilled, eqRunes, { eqRuneMods, locName, locStat });
            return (
              <RuneSocketPip key={idx} rune={spec.runeText} accentOf={spec.accent} filled={spec.filled} size="xs" />
            );
          })}
        </span>
      )}
    </div>
  );
}

function candidateTitleText(candidate: OverlayComparisonResult["candidate"]): string {
  if (candidate.name) return candidate.name;
  return candidate.base_type ?? "";
}

function CandidateItemHeaderCard({
  comparison,
  locName,
  locStat,
}: {
  comparison: OverlayComparisonResult;
  locName: (s: string) => string;
  locStat: (s: string) => string;
}) {
  const { candidate, equipped } = comparison;
  const baseType = candidate.base_type ?? "";
  const showBase = Boolean(baseType) && baseType !== candidate.name;
  const ilvlSuffix = candidate.item_level ? ` · iLvl ${candidate.item_level}` : "";

  return (
    <div className="rounded-lg border border-[#3d2324] bg-[#110809] p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className={`truncate font-serif text-sm font-semibold ${rarityTextClass(candidate.rarity)}`}>
            {locName(candidateTitleText(candidate))}
          </div>
          {showBase && <div className="truncate text-[11px] text-[#a69590]">{locName(baseType)}</div>}
        </div>
        <div className="shrink-0 text-right font-mono text-[10.5px] text-[#8a7671]">
          {locName(candidate.item_class ?? "")}
          {ilvlSuffix}
        </div>
      </div>
      <CandidateSocketsStrip
        candRuneMods={candidate.rune_mods ?? []}
        sockets={candidate.sockets}
        locStat={locStat}
      />
      {equipped && <EquippedItemStrip equipped={equipped} locName={locName} locStat={locStat} />}
    </div>
  );
}

interface StatChangeRow {
  label: string;
  before: number;
  after: number;
}

function collectCharacterStatRows(
  character: NonNullable<OverlayComparisonResult["deltas"]["character"]>,
  lifeLabel: string
): StatChangeRow[] {
  const candidates: [string, number | undefined, number | undefined][] = [
    [lifeLabel, character.life_before, character.life_after],
    ["ES", character.energy_shield_before, character.energy_shield_after],
    ["EHP", character.ehp_before, character.ehp_after],
  ];
  const out: StatChangeRow[] = [];
  for (const [label, before, after] of candidates) {
    if (before !== undefined && after !== undefined && Math.round(after) !== Math.round(before)) {
      out.push({ label, before, after });
    }
  }
  return out;
}

function formatTranslationNote(
  source: string | undefined,
  translated: boolean | undefined,
  t: ReturnType<typeof useI18n>["t"]
): string {
  if (source === "game_data") return ` (${t("cmp.tr_game")})`;
  if (source === "ai_cli") return ` (${t("cmp.tr_cli")})`;
  return translated ? ` (${t("cmp.tr_any")})` : "";
}

function CharacterDpsHeadline({
  character,
  dpsBefore,
  dpsAfter,
  num,
}: {
  character: NonNullable<OverlayComparisonResult["deltas"]["character"]>;
  dpsBefore: number;
  dpsAfter: number;
  num: (v: number) => string;
}) {
  const { t } = useI18n();
  const noBarrageAfter = character.dps_after_without_barrage;
  const noBarrageBefore = character.dps_before_without_barrage;
  return (
    <div className="flex items-baseline justify-between gap-2">
      <div>
        <div className="text-[10px] uppercase tracking-wider text-[#c9a86a]">
          {t("cmp.character", { stat: character.dps_label })}
        </div>
        <div className="font-mono text-xl font-bold text-[#f3cf88]">
          {num(Math.round(dpsAfter))}
          <span className="ml-1.5 text-xs font-normal text-[#8e7a74]">
            ({t("cmp.was", { n: num(Math.round(dpsBefore)) })})
          </span>
        </div>
        {noBarrageAfter !== undefined && noBarrageBefore !== undefined && (
          <div className="font-mono text-xs text-[#c9b8a8]" title={t("stats.no_barrage_hint")}>
            {t("stats.no_barrage")}: {num(Math.round(noBarrageAfter))}
            <span className="ml-1.5 text-[#8e7a74]">
              ({t("cmp.was", { n: num(Math.round(noBarrageBefore)) })})
            </span>
          </div>
        )}
      </div>
      {character.dps_pct !== null && (
        <div className={`rounded-md border px-2 py-1 font-mono text-sm font-bold ${deltaBadgeTone(character.dps_pct)}`}>
          {character.dps_pct > 0 ? "+" : ""}
          {character.dps_pct}%
        </div>
      )}
    </div>
  );
}

function CharacterDpsCard({
  comparison,
  character,
  dpsBefore,
  dpsAfter,
  slotLabel,
}: {
  comparison: OverlayComparisonResult;
  character: NonNullable<OverlayComparisonResult["deltas"]["character"]>;
  dpsBefore: number;
  dpsAfter: number;
  slotLabel: string;
}) {
  const { lang, t, ts } = useI18n();
  const num = (v: number) => v.toLocaleString(lang);
  const statRows = collectCharacterStatRows(character, ts("Life"));
  const pobSlotText = character.slot === comparison.matched_slot ? slotLabel : ts(character.pob_slot || "");
  const trSuffix = formatTranslationNote(comparison.translation?.source, character.translated, t);

  return (
    <div className="rounded-lg border border-[#dfba78]/40 bg-gradient-to-b from-[#21140f] to-[#110809] p-3">
      <CharacterDpsHeadline character={character} dpsBefore={dpsBefore} dpsAfter={dpsAfter} num={num} />
      <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px]">
        {statRows.map(({ label, before, after }) => (
          <span
            key={label}
            className={`rounded border px-1.5 py-0.5 ${
              after > before
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-rose-500/30 bg-rose-500/10 text-rose-300"
            }`}
          >
            {label} {num(Math.round(before))} → {num(Math.round(after))}
          </span>
        ))}
        <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#8f7c77]">
          {t("cmp.by_pob", { slot: pobSlotText })}
          {trSuffix}
        </span>
      </div>
      {character.unsupported && character.unsupported.length > 0 && (
        <div className="mt-1.5 text-[10px] text-[#a08a7f]">
          {t("cmp.unsupported", { n: character.unsupported.length })} {character.unsupported.join(" · ")}
        </div>
      )}
    </div>
  );
}

function WeaponSubDpsPills({
  dpsDelta,
}: {
  dpsDelta: NonNullable<OverlayComparisonResult["deltas"]["dps"]>;
}) {
  const pills: [string, number, string][] = [
    ["pDPS", dpsDelta.pdps_diff, "text-[#dcd1c7]"],
    ["eDPS", dpsDelta.edps_diff, "text-[#8fc7f8]"],
    ["cDPS", dpsDelta.cdps_diff, "text-[#d8b4fe]"],
  ];
  return (
    <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px]">
      {pills
        .filter(([, diff]) => diff !== 0)
        .map(([name, diff, color]) => (
          <span key={name} className={`rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 ${color}`}>
            {name} {diff > 0 ? "+" : ""}
            {diff}
          </span>
        ))}
    </div>
  );
}

function WeaponDpsSection({
  dpsDelta,
  candidateDps,
  characterShown,
}: {
  dpsDelta: OverlayComparisonResult["deltas"]["dps"];
  candidateDps: OverlayComparisonResult["candidate"]["dps"];
  characterShown: boolean;
}) {
  const { lang, t } = useI18n();
  const num = (v: number) => v.toLocaleString(lang);

  if (dpsDelta) {
    return (
      <div className="rounded-lg border border-[#4c2d23] bg-gradient-to-b from-[#1a0e10] to-[#110809] p-3">
        <div className="flex items-baseline justify-between gap-2">
          <div>
            <div className="text-[10px] uppercase tracking-wider text-[#9c8983]">
              {t("cmp.weapon_dps")}
              {!characterShown && (
                <span className="ml-1 normal-case tracking-normal text-[#8a7671]">
                  · {t("cmp.weapon_only")}
                </span>
              )}
            </div>
            <div className="font-mono text-xl font-bold text-[#f3cf88]">
              {num(dpsDelta.candidate_total)}
              <span className="ml-1.5 text-xs font-normal text-[#8e7a74]">
                ({t("cmp.was", { n: num(dpsDelta.equipped_total) })})
              </span>
            </div>
          </div>
          <div className={`rounded-md border px-2 py-1 font-mono text-sm font-bold ${deltaBadgeTone(dpsDelta.diff)}`}>
            {dpsDelta.pct > 0 ? "+" : ""}
            {dpsDelta.pct}%
          </div>
        </div>
        <WeaponSubDpsPills dpsDelta={dpsDelta} />
      </div>
    );
  }

  if (!candidateDps?.total_dps) return null;
  return (
    <div className="rounded-lg border border-[#4c2d23] bg-[#140a0b] p-3">
      <div className="flex items-baseline justify-between">
        <span className="text-[10px] uppercase tracking-wider text-[#9c8983]">{t("cmp.weapon_dps")}</span>
        <span className="font-mono text-lg font-bold text-[#f3cf88]">{num(candidateDps.total_dps)}</span>
      </div>
      <div className="mt-1 flex flex-wrap gap-2 font-mono text-[11px] text-[#a69590]">
        <span>pDPS {candidateDps.physical_dps}</span>
        <span>eDPS {candidateDps.elemental_dps}</span>
        <span>APS {candidateDps.attacks_per_second}</span>
      </div>
    </div>
  );
}

function CharacterPendingBanner({
  characterPending,
  pendingTimedOut,
}: {
  characterPending: boolean;
  pendingTimedOut: boolean;
}) {
  const { t } = useI18n();
  if (!characterPending) return null;
  if (pendingTimedOut) {
    return (
      <div className="rounded-lg border border-[#3a2a22] bg-[#120a0b] p-2.5 text-[11px] text-[#b49f99]">
        {t("cmp.pending_timeout")}
      </div>
    );
  }
  return (
    <div className="rounded-lg border border-[#dfba78]/25 bg-[#120a0b] p-2.5 text-[11px] text-[#c9a86a]">
      <span className="animate-pulse">{t("cmp.pending_title")}</span> {t("cmp.pending_body")}
    </div>
  );
}

function shouldShowMissingReason(opts: {
  itemOnly: boolean;
  characterShown: boolean;
  characterPending: boolean;
}): boolean {
  if (opts.itemOnly || opts.characterShown) return false;
  return !opts.characterPending;
}

function CharacterStatusNotices({
  comparison,
  itemOnly,
  characterShown,
  characterPending,
  pendingTimedOut,
}: {
  comparison: OverlayComparisonResult;
  itemOnly: boolean;
  characterShown: boolean;
  characterPending: boolean;
  pendingTimedOut: boolean;
}) {
  const { t, ts } = useI18n();
  const missing = comparison.character_unavailable;
  const showMissing = shouldShowMissingReason({ itemOnly, characterShown, characterPending }) && Boolean(missing);
  return (
    <>
      <CharacterPendingBanner characterPending={characterPending} pendingTimedOut={pendingTimedOut} />
      {showMissing && missing && (
        <div
          className="rounded-lg border border-[#3a2a22] bg-[#120a0b] p-2.5 text-[11px] leading-snug text-[#b49f99]"
          data-reason={missing.code}
        >
          <span className="font-semibold text-[#c9a86a]">{t("cmp.no_character")}</span> {ts(missing.message)}
          {missing.detail && (
            <span className="mt-0.5 block text-[10px] text-[#8a7671]">{missing.detail}</span>
          )}
        </div>
      )}
      {comparison.translation?.note && (
        <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-2.5 text-[11px] leading-snug text-amber-200">
          {ts(comparison.translation.note)}
        </div>
      )}
    </>
  );
}

function DeltaPillsSection({
  hiDeltas,
  defDeltas,
}: {
  hiDeltas: Record<string, number>;
  defDeltas: Record<string, number>;
}) {
  const entries = [...Object.entries(hiDeltas), ...Object.entries(defDeltas)];
  if (entries.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {entries.map(([k, v]) => (
        <span
          key={k}
          className={`rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
            v > 0
              ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-300"
              : "border-rose-500/35 bg-rose-500/12 text-rose-300"
          }`}
        >
          {v > 0 ? "+" : ""}
          {v} {statLabel(k)}
        </span>
      ))}
    </div>
  );
}

function ResistanceImpactSection({
  impacts,
}: {
  impacts: OverlayComparisonResult["resistance_impact"];
}) {
  const { t, ts } = useI18n();
  if (impacts.length === 0) return null;
  const rowTone = (status: string) => {
    if (status === "drops_below_cap") return "border-rose-500/50 bg-rose-500/15 text-rose-200";
    if (status === "reaches_cap") return "border-emerald-500/50 bg-emerald-500/15 text-emerald-200";
    return "border-[#2a181a] bg-[#0b0607] text-[#d6c9bf]";
  };

  return (
    <div className="rounded-lg border border-[#352022] bg-[#110809] p-2.5">
      <div className="mb-1.5 flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-[#b7a39c]">
        <Shield className="h-3 w-3 text-[#dfba78]" />
        {t("cmp.res_impact")}
      </div>
      <div className="grid grid-cols-2 gap-1.5">
        {impacts.map((r) => (
          <div
            key={r.element}
            className={`flex items-center justify-between rounded border px-2 py-1 font-mono text-[11px] ${rowTone(
              r.status
            )}`}
          >
            <span>{ts(r.label)}</span>
            <span>
              {r.current}% → <strong>{r.projected}%</strong>
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

function ComparisonWarningsAndMods({
  warnings,
  otherMods,
  locStat,
}: {
  warnings: string[];
  otherMods: string[];
  locStat: (s: string) => string;
}) {
  const { ts } = useI18n();
  return (
    <>
      {warnings.length > 0 && (
        <div className="space-y-1">
          {warnings.map((w, i) => (
            <div
              key={i}
              className="flex items-center gap-1.5 rounded-md border border-rose-500/45 bg-rose-500/15 px-2.5 py-1.5 text-[11.5px] font-medium text-rose-200"
            >
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
              <span>{ts(w)}</span>
            </div>
          ))}
        </div>
      )}
      {otherMods.length > 0 && (
        <div className="max-h-28 overflow-y-auto rounded-lg border border-[#2a1719] bg-[#0c0607] px-2.5 py-2">
          <ul className="space-y-0.5 text-[11px] text-[#9eb4e8]">
            {otherMods.slice(0, 8).map((mod, idx) => (
              <li key={idx} className="leading-snug">
                {locStat(mod)}
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

function EquipAndAskFooter({
  applied,
  canEquip,
  isEquipping,
  equipError,
  slotLabel,
  itemOnly,
  askAIDisabled,
  locName,
  onEquip,
  onAskAI,
}: {
  applied: OverlayComparisonResult["applied"];
  canEquip: boolean;
  isEquipping: boolean;
  equipError: string;
  slotLabel: string;
  itemOnly: boolean;
  askAIDisabled: boolean;
  locName: (s: string) => string;
  onEquip: () => void;
  onAskAI: () => void;
}) {
  const { t, ts } = useI18n();
  const replacedSuffix = applied?.replaced ? ` ${t("cmp.replaced", { name: locName(applied.replaced) })}` : "";
  return (
    <>
      {applied && (
        <div
          className="flex items-start gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1.5 text-[11.5px] leading-snug text-emerald-200"
          data-applied={applied.slot}
        >
          <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            {t("cmp.applied", { slot: ts(applied.slot_label) })}
            {replacedSuffix}
          </span>
        </div>
      )}
      {canEquip && (
        <button
          type="button"
          disabled={isEquipping}
          onClick={onEquip}
          title={t("cmp.equip_tip")}
          className="flex w-full items-center justify-center gap-1.5 rounded-md border border-emerald-500/45 bg-emerald-500/15 px-3 py-2 text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/25 disabled:opacity-50"
        >
          {isEquipping ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
          {ts("Equipped")}
          <span className="font-normal text-emerald-300/80">· {t("cmp.equip_note", { slot: slotLabel })}</span>
        </button>
      )}
      {equipError && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-[11.5px] text-rose-200">
          {equipError}
        </div>
      )}
      {!itemOnly && (
        <button
          type="button"
          onClick={onAskAI}
          disabled={askAIDisabled}
          className="disabled:opacity-50 flex w-full items-center justify-center gap-1.5 rounded-md border border-[#c94648] bg-gradient-to-b from-[#b83335] to-[#9e2a2b] px-3 py-2 text-xs font-semibold text-[#fff8f0] shadow transition hover:from-[#c93d3f] hover:to-[#ab2d2f]"
        >
          <Sparkles className="h-3.5 w-3.5" />
          {t("cmp.ask_ai")}
        </button>
      )}
    </>
  );
}

function canEquipCandidate(comparison: OverlayComparisonResult, characterShown: boolean): boolean {
  if (comparison.applied || !characterShown) return false;
  const hasSessionSlot = Boolean(comparison.session_id && comparison.matched_slot);
  return hasSessionSlot && comparison.deltas.character?.slot === comparison.matched_slot;
}

function collectLocalizationInputs(comparison: OverlayComparisonResult) {
  const { candidate, equipped, applied } = comparison;
  const candRuneMods = candidate.rune_mods ?? [];
  const eqRunes = equipped?.runes ?? [];
  const eqRuneMods = equipped?.rune_mods ?? [];
  const valueLines = (comparison.item_value?.mods ?? []).flatMap((m) => m.lines);
  const names = [
    candidate.name,
    candidate.base_type,
    candidate.item_class,
    equipped?.name,
    applied?.replaced,
    ...eqRunes,
  ].filter((name): name is string => Boolean(name));
  const stats = [...(candidate.mods ?? []), ...candRuneMods, ...eqRuneMods, ...valueLines];
  return { names, stats, valueLines };
}

function resolveCharacterDpsRange(
  character: OverlayComparisonResult["deltas"]["character"]
): {
  entry: NonNullable<OverlayComparisonResult["deltas"]["character"]>;
  before: number;
  after: number;
} | null {
  if (!character) return null;
  if (character.dps_before === null || character.dps_after === null) return null;
  return { entry: character, before: character.dps_before, after: character.dps_after };
}

function deriveComparisonFlags(comparison: OverlayComparisonResult) {
  const charRange = resolveCharacterDpsRange(comparison.deltas.character);
  const hasCharDps = charRange !== null;
  const characterPending = !comparison.deltas.character && Boolean(comparison.character_pending);
  const itemOnly = comparison.character_unavailable?.code === "no_build" && Boolean(comparison.item_value);
  return { charRange, hasCharDps, characterPending, itemOnly };
}

function filterNonTieredMods(
  mods: string[] | undefined,
  valueLines: string[],
  locStat: (s: string) => string
): string[] {
  if (!mods) return [];
  const tiered = new Set(valueLines.map(locStat));
  return mods.filter((mod) => !tiered.has(locStat(mod)));
}

/** Item comparison against the equipped gear: shared by the overlay and the main app. */
export default function ComparisonCard({
  comparison,
  rawText,
  pendingTimedOut,
  isEquipping,
  equipError,
  onSelectSlot,
  onClear,
  onEquip,
  onAskAI,
  askAIDisabled = false,
}: ComparisonCardProps) {
  const { ts } = useI18n();
  const { charRange, hasCharDps, characterPending, itemOnly } = deriveComparisonFlags(comparison);
  const { names, stats, valueLines } = collectLocalizationInputs(comparison);
  const { locName, locStat } = useLocalizedGameTexts(names, stats);
  const otherMods = filterNonTieredMods(comparison.candidate.mods, valueLines, locStat);
  const slotLabel = ts(comparison.matched_slot_label ?? "");

  return (
    <div className="space-y-2.5">
      <ComparisonTopBar
        comparison={comparison}
        itemOnly={itemOnly}
        slotLabel={slotLabel}
        onSelectSlot={onSelectSlot}
        onClear={onClear}
      />
      <CandidateItemHeaderCard comparison={comparison} locName={locName} locStat={locStat} />
      {charRange && (
        <CharacterDpsCard
          comparison={comparison}
          character={charRange.entry}
          dpsBefore={charRange.before}
          dpsAfter={charRange.after}
          slotLabel={slotLabel}
        />
      )}
      <WeaponDpsSection
        dpsDelta={comparison.deltas.dps}
        candidateDps={comparison.candidate.dps}
        characterShown={hasCharDps}
      />
      <CharacterStatusNotices
        comparison={comparison}
        itemOnly={itemOnly}
        characterShown={hasCharDps}
        characterPending={characterPending}
        pendingTimedOut={pendingTimedOut}
      />
      <DeltaPillsSection
        hiDeltas={comparison.deltas.highlights ?? {}}
        defDeltas={comparison.deltas.defences ?? {}}
      />
      <ResistanceImpactSection impacts={comparison.resistance_impact} />
      <ComparisonWarningsAndMods
        warnings={comparison.warnings}
        otherMods={otherMods}
        locStat={locStat}
      />
      {comparison.item_value && <ItemValueSection value={comparison.item_value} rawText={rawText} />}
      <EquipAndAskFooter
        applied={comparison.applied}
        canEquip={canEquipCandidate(comparison, hasCharDps)}
        isEquipping={isEquipping}
        equipError={equipError}
        slotLabel={slotLabel}
        itemOnly={itemOnly}
        askAIDisabled={askAIDisabled}
        locName={locName}
        onEquip={onEquip}
        onAskAI={onAskAI}
      />
    </div>
  );
}
