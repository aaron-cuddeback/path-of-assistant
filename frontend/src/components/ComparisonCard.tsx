"use client";

import { AlertTriangle, CheckCircle2, Loader2, Shield, Sparkles, Trash2 } from "lucide-react";
import { OverlayComparisonResult } from "@/lib/api";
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

function rarityTextClass(rarity?: string | null): string {
  switch ((rarity || "").toLowerCase()) {
    case "unique":
      return "text-[#e08245]";
    case "rare":
      return "text-[#f2d079]";
    case "magic":
      return "text-[#8ea6ff]";
    default:
      return "text-[#e6dfd7]";
  }
}

function verdictStyle(verdict: OverlayComparisonResult["verdict"]): {
  label: MessageKey;
  cls: string;
} {
  switch (verdict) {
    case "upgrade":
      return {
        label: "cmp.upgrade",
        cls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-300",
      };
    case "downgrade":
      return {
        label: "cmp.downgrade",
        cls: "border-rose-500/45 bg-rose-500/15 text-rose-300",
      };
    case "sidegrade":
      return {
        label: "cmp.sidegrade",
        cls: "border-[#dfba78]/45 bg-[#dfba78]/15 text-[#f2d291]",
      };
    default:
      return {
        label: "cmp.inspect",
        cls: "border-zinc-500/40 bg-zinc-500/15 text-zinc-200",
      };
  }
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
  const { lang, t, ts } = useI18n();
  const vStyle = verdictStyle(comparison.verdict);
  const num = (value: number) => value.toLocaleString(lang);
  const dpsDelta = comparison.deltas.dps;
  const character = comparison.deltas.character;
  const characterShown = Boolean(
    character && character.dps_after !== null && character.dps_before !== null
  );
  const translation = comparison.translation;
  const characterPending = !character && Boolean(comparison.character_pending);
  const characterMissing = comparison.character_unavailable;
  // Nothing to equip it on: the card is only about the item itself
  const itemOnly = characterMissing?.code === "no_build" && Boolean(comparison.item_value);
  const defDeltas = comparison.deltas.defences || {};
  const hiDeltas = comparison.deltas.highlights || {};
  const applied = comparison.applied;
  const candRuneMods = comparison.candidate.rune_mods || [];
  const candFilled = candRuneMods.length;
  const candSockets = Math.max(comparison.candidate.sockets ?? 0, candFilled);
  const candEmpty = Math.max(0, candSockets - candFilled);
  const eqRunes = comparison.equipped?.runes || [];
  const eqRuneMods = comparison.equipped?.rune_mods || [];
  const eqFilled = eqRunes.length > 0 ? eqRunes.length : eqRuneMods.length;
  const eqSockets = Math.max(comparison.equipped?.sockets ?? 0, eqFilled);
  const { candidate, equipped } = comparison;
  const valueLines = (comparison.item_value?.mods || []).flatMap((m) => m.lines);
  const { locName, locStat } = useLocalizedGameTexts(
    [candidate.name, candidate.base_type, candidate.item_class, equipped?.name, applied?.replaced, ...eqRunes].filter(
      (name): name is string => Boolean(name)
    ),
    [...(candidate.mods || []), ...candRuneMods, ...eqRuneMods, ...valueLines]
  );
  // Mods listed with their tier further down are not listed twice
  const tiered = new Set(valueLines.map(locStat));
  const otherMods = (candidate.mods || []).filter((mod) => !tiered.has(locStat(mod)));
  const slotLabel = ts(comparison.matched_slot_label || "");
  // "Equipped" needs PoB2's result for exactly the slot shown (for rings: the one selected)
  const canEquip =
    !applied &&
    characterShown &&
    Boolean(comparison.session_id) &&
    Boolean(comparison.matched_slot) &&
    character?.slot === comparison.matched_slot;

  return (
    <div className="space-y-2.5">
      {/* Verdict + Slot Selector */}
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

      {/* Item Header */}
      <div className="rounded-lg border border-[#3d2324] bg-[#110809] p-3">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div
              className={`truncate font-serif text-sm font-semibold ${rarityTextClass(
                comparison.candidate.rarity
              )}`}
            >
              {locName(candidate.name || candidate.base_type || "")}
            </div>
            {comparison.candidate.base_type &&
              comparison.candidate.base_type !== comparison.candidate.name && (
                <div className="truncate text-[11px] text-[#a69590]">
                  {locName(candidate.base_type || "")}
                </div>
              )}
          </div>
          <div className="shrink-0 text-right font-mono text-[10.5px] text-[#8a7671]">
            {locName(candidate.item_class || "")}
            {comparison.candidate.item_level ? ` · iLvl ${comparison.candidate.item_level}` : ""}
          </div>
        </div>

        {candSockets > 0 && (
          <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-[#261416] pt-1.5 text-[11px]">
            <span className="inline-flex items-center gap-1">
              {Array.from({ length: Math.min(candSockets, 4) }).map((_, idx) => (
                <RuneSocketPip
                  key={idx}
                  rune={idx < candFilled ? locStat(candRuneMods[idx]) : undefined}
                  accentOf={idx < candFilled ? candRuneMods[idx] : undefined}
                  filled={idx < candFilled}
                  size="xs"
                />
              ))}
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
        )}

        {comparison.equipped && (
          <div className="mt-2 flex items-center justify-between gap-2 border-t border-[#261416] pt-1.5 text-[11px] text-[#8f7c77]">
            <span className="truncate">
              {ts("Equipped")}: <span className="text-[#d6c9bf]">{locName(comparison.equipped.name || "")}</span>
            </span>
            {eqSockets > 0 && (
              <span className="inline-flex shrink-0 items-center gap-1" title={eqRunes.map(locName).join(", ") || t("item.sockets")}>
                {Array.from({ length: Math.min(eqSockets, 4) }).map((_, idx) => (
                  <RuneSocketPip
                    key={idx}
                    rune={idx < eqFilled ? locName(eqRunes[idx] || "") || locStat(eqRuneMods[idx] || "") : undefined}
                    accentOf={idx < eqFilled ? eqRunes[idx] || eqRuneMods[idx] : undefined}
                    filled={idx < eqFilled}
                    size="xs"
                  />
                ))}
              </span>
            )}
          </div>
        )}
      </div>

      {/* Character DPS from the user's own PoB2 (exact) */}
      {character && character.dps_after !== null && character.dps_before !== null && (
        <div className="rounded-lg border border-[#dfba78]/40 bg-gradient-to-b from-[#21140f] to-[#110809] p-3">
          <div className="flex items-baseline justify-between gap-2">
            <div>
              <div className="text-[10px] uppercase tracking-wider text-[#c9a86a]">
                {t("cmp.character", { stat: character.dps_label })}
              </div>
              <div className="font-mono text-xl font-bold text-[#f3cf88]">
                {num(Math.round(character.dps_after))}
                <span className="ml-1.5 text-xs font-normal text-[#8e7a74]">
                  ({t("cmp.was", { n: num(Math.round(character.dps_before)) })})
                </span>
              </div>
              {character.dps_after_without_barrage !== undefined && character.dps_before_without_barrage !== undefined && (
                <div className="font-mono text-xs text-[#c9b8a8]" title={t("stats.no_barrage_hint")}>
                  {t("stats.no_barrage")}: {num(Math.round(character.dps_after_without_barrage))}
                  <span className="ml-1.5 text-[#8e7a74]">
                    ({t("cmp.was", { n: num(Math.round(character.dps_before_without_barrage)) })})
                  </span>
                </div>
              )}
            </div>
            {character.dps_pct !== null && (
              <div
                className={`rounded-md border px-2 py-1 font-mono text-sm font-bold ${
                  character.dps_pct > 0
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                    : character.dps_pct < 0
                    ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                    : "border-zinc-600/40 bg-zinc-700/20 text-zinc-300"
                }`}
              >
                {character.dps_pct > 0 ? "+" : ""}
                {character.dps_pct}%
              </div>
            )}
          </div>
          <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px]">
            {(
              [
                [ts("Life"), character.life_before, character.life_after],
                ["ES", character.energy_shield_before, character.energy_shield_after],
                ["EHP", character.ehp_before, character.ehp_after],
              ] as [string, number | undefined, number | undefined][]
            )
              .filter(
                ([, before, after]) =>
                  before !== undefined && after !== undefined && Math.round(after) !== Math.round(before)
              )
              .map(([label, before, after]) => (
                <span
                  key={label}
                  className={`rounded border px-1.5 py-0.5 ${
                    (after as number) > (before as number)
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                      : "border-rose-500/30 bg-rose-500/10 text-rose-300"
                  }`}
                >
                  {label} {num(Math.round(before as number))} → {num(Math.round(after as number))}
                </span>
              ))}
            <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#8f7c77]">
              {t("cmp.by_pob", {
                slot: character.slot === comparison.matched_slot ? slotLabel : ts(character.pob_slot || ""),
              })}
              {translation?.source === "game_data"
                ? ` (${t("cmp.tr_game")})`
                : translation?.source === "ai_cli"
                ? ` (${t("cmp.tr_cli")})`
                : character.translated
                ? ` (${t("cmp.tr_any")})`
                : ""}
            </span>
          </div>
          {character.unsupported && character.unsupported.length > 0 && (
            <div className="mt-1.5 text-[10px] text-[#a08a7f]">
              {t("cmp.unsupported", { n: character.unsupported.length })}{" "}
              {character.unsupported.join(" · ")}
            </div>
          )}
        </div>
      )}
      {characterPending && !pendingTimedOut && (
        <div className="rounded-lg border border-[#dfba78]/25 bg-[#120a0b] p-2.5 text-[11px] text-[#c9a86a]">
          <span className="animate-pulse">{t("cmp.pending_title")}</span>{" "}
          {t("cmp.pending_body")}
        </div>
      )}
      {characterPending && pendingTimedOut && (
        <div className="rounded-lg border border-[#3a2a22] bg-[#120a0b] p-2.5 text-[11px] text-[#b49f99]">
          {t("cmp.pending_timeout")}
        </div>
      )}

      {/* Weapon DPS Delta */}
      {dpsDelta ? (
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
            <div
              className={`rounded-md border px-2 py-1 font-mono text-sm font-bold ${
                dpsDelta.diff > 0
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : dpsDelta.diff < 0
                  ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                  : "border-zinc-600/40 bg-zinc-700/20 text-zinc-300"
              }`}
            >
              {dpsDelta.pct > 0 ? "+" : ""}
              {dpsDelta.pct}%
            </div>
          </div>
          <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px]">
            {dpsDelta.pdps_diff !== 0 && (
              <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#dcd1c7]">
                pDPS {dpsDelta.pdps_diff > 0 ? "+" : ""}
                {dpsDelta.pdps_diff}
              </span>
            )}
            {dpsDelta.edps_diff !== 0 && (
              <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#8fc7f8]">
                eDPS {dpsDelta.edps_diff > 0 ? "+" : ""}
                {dpsDelta.edps_diff}
              </span>
            )}
            {dpsDelta.cdps_diff !== 0 && (
              <span className="rounded border border-[#2d1a1c] bg-[#0c0607] px-1.5 py-0.5 text-[#d8b4fe]">
                cDPS {dpsDelta.cdps_diff > 0 ? "+" : ""}
                {dpsDelta.cdps_diff}
              </span>
            )}
          </div>
        </div>
      ) : comparison.candidate.dps?.total_dps ? (
        <div className="rounded-lg border border-[#4c2d23] bg-[#140a0b] p-3">
          <div className="flex items-baseline justify-between">
            <span className="text-[10px] uppercase tracking-wider text-[#9c8983]">
              {t("cmp.weapon_dps")}
            </span>
            <span className="font-mono text-lg font-bold text-[#f3cf88]">
              {num(comparison.candidate.dps.total_dps)}
            </span>
          </div>
          <div className="mt-1 flex flex-wrap gap-2 font-mono text-[11px] text-[#a69590]">
            <span>pDPS {comparison.candidate.dps.physical_dps}</span>
            <span>eDPS {comparison.candidate.dps.elemental_dps}</span>
            <span>APS {comparison.candidate.dps.attacks_per_second}</span>
          </div>
        </div>
      ) : null}

      {/* Why there is no PoB2 character DPS (display only) */}
      {!itemOnly && !characterShown && !characterPending && characterMissing && (
        <div
          className="rounded-lg border border-[#3a2a22] bg-[#120a0b] p-2.5 text-[11px] leading-snug text-[#b49f99]"
          data-reason={characterMissing.code}
        >
          <span className="font-semibold text-[#c9a86a]">{t("cmp.no_character")}</span>{" "}
          {ts(characterMissing.message)}
          {characterMissing.detail && (
            <span className="mt-0.5 block text-[10px] text-[#8a7671]">{characterMissing.detail}</span>
          )}
        </div>
      )}
      {translation?.note && (
        <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-2.5 text-[11px] leading-snug text-amber-200">
          {ts(translation.note)}
        </div>
      )}

      {/* Defences & Highlights Delta Pills */}
      {(Object.keys(defDeltas).length > 0 || Object.keys(hiDeltas).length > 0) && (
        <div className="flex flex-wrap gap-1.5">
          {Object.entries(hiDeltas).map(([k, v]) => (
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
          {Object.entries(defDeltas).map(([k, v]) => (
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
      )}

      {/* Live PoB2 Resistance Cap Impact */}
      {comparison.resistance_impact.length > 0 && (
        <div className="rounded-lg border border-[#352022] bg-[#110809] p-2.5">
          <div className="mb-1.5 flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-[#b7a39c]">
            <Shield className="h-3 w-3 text-[#dfba78]" />
            {t("cmp.res_impact")}
          </div>
          <div className="grid grid-cols-2 gap-1.5">
            {comparison.resistance_impact.map((r) => (
              <div
                key={r.element}
                className={`flex items-center justify-between rounded border px-2 py-1 font-mono text-[11px] ${
                  r.status === "drops_below_cap"
                    ? "border-rose-500/50 bg-rose-500/15 text-rose-200"
                    : r.status === "reaches_cap"
                    ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-200"
                    : "border-[#2a181a] bg-[#0b0607] text-[#d6c9bf]"
                }`}
              >
                <span>{ts(r.label)}</span>
                <span>
                  {r.current}% → <strong>{r.projected}%</strong>
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Warnings */}
      {comparison.warnings.length > 0 && (
        <div className="space-y-1">
          {comparison.warnings.map((w, i) => (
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

      {/* Candidate Key Mods */}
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

      {/* Mod tiers and whether another build could use the item */}
      {comparison.item_value && <ItemValueSection value={comparison.item_value} rawText={rawText} />}

      {/* "Equipped": update the session build without a PoB2 re-import */}
      {applied && (
        <div
          className="flex items-start gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1.5 text-[11.5px] leading-snug text-emerald-200"
          data-applied={applied.slot}
        >
          <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            {t("cmp.applied", { slot: ts(applied.slot_label) })}
            {applied.replaced ? ` ${t("cmp.replaced", { name: locName(applied.replaced) })}` : ""}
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
          {isEquipping ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <CheckCircle2 className="h-3.5 w-3.5" />
          )}
          {ts("Equipped")}
          <span className="font-normal text-emerald-300/80">· {t("cmp.equip_note", { slot: slotLabel })}</span>
        </button>
      )}
      {equipError && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-[11.5px] text-rose-200">
          {equipError}
        </div>
      )}

      {/* 1-Click Ask AI CTA */}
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
    </div>
  );
}
