"use client";

import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { type ItemRating, type MobalyticsItem } from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";

const COLORS: Record<string, { backgroundColor: string; color: string }> = {
  Excellent: { backgroundColor: "#6fd584", color: "#04140a" },
  Good: { backgroundColor: "#b3c85c", color: "#111405" },
  OK: { backgroundColor: "#c8ad84", color: "#1d150a" },
  Weak: { backgroundColor: "#e08b4c", color: "#1f0f03" },
  "Very weak": { backgroundColor: "#e06666", color: "#1f0606" },
};

const RUNE_ACCENT_RULES: [RegExp, string][] = [
  [/desert|fire|flame|wildfire|burn|ignite|ember/, "#f2994a"],
  [/glacial|cold|frost|ice|freeze|chill/, "#6fd4f7"],
  [/storm|lightning|shock|tempest|thunder/, "#84a9ff"],
  [/soul core|talisman|idol/, "#e6bc6a"],
  [/chaos|poison|venom|corrupt|amethyst/, "#c084f5"],
  [/iron|stone|physical|armour|armor/, "#d8c4a6"],
  [/body|life|rebirth|blood/, "#eb7373"],
  [/mind|mana|inspiration|vision/, "#75c7f0"],
];

export function ratingColors(rating: string) {
  return COLORS[rating] ?? { backgroundColor: "#5a5a5a", color: "#f2f2f2" };
}

export const CARD_WIDTH = 360;
export const CARD_MARGIN = 8;

/** Next to the equipment board when there is room, so no item is covered; else next to the item. */
export function cardLeft(box: DOMRect, board?: DOMRect): number {
  const fits = (r: DOMRect) => r.right + 12 + CARD_WIDTH <= window.innerWidth - CARD_MARGIN;
  if (board && fits(board)) return board.right + 12;
  return fits(box) ? box.right + 12 : Math.max(CARD_MARGIN, box.left - CARD_WIDTH - 12);
}

function extractLegacyRunes(modifiers: string[]): string[] {
  return modifiers
    .filter((m) => m.startsWith("Rune:"))
    .map((m) => m.slice(5).trim())
    .filter((r) => Boolean(r) && r.toLowerCase() !== "none");
}

function filterOwnMods(modifiers: string[], runeMods: string[]): string[] {
  const left = [...runeMods];
  return modifiers.filter((m) => {
    if (m.startsWith("Rune:")) return false;
    const at = left.indexOf(m);
    if (at === -1) return true;
    left.splice(at, 1);
    return false;
  });
}

/** An item's own mods and its rune mods, which older imports keep as "Rune: <name>" lines. */
export function splitMods(item: MobalyticsItem) {
  const runeMods = item.rune_mods ?? [];
  const runes = item.runes?.length ? item.runes : extractLegacyRunes(item.modifiers);
  const own = filterOwnMods(item.modifiers, runeMods);
  const filledSockets = runes.length > 0 ? runes.length : runeMods.length;
  const totalSockets = Math.max(item.sockets ?? 0, filledSockets);
  const emptySockets = Math.max(0, totalSockets - filledSockets);
  return { own, runeMods, runes, filledSockets, totalSockets, emptySockets };
}

/** Authentic PoE 2 socket glow color for a rune / soul core name. */
export function runeAccent(name?: string): string {
  const normalized = (name || "").toLowerCase();
  const match = RUNE_ACCENT_RULES.find(([pattern]) => pattern.test(normalized));
  return match ? match[1] : "#73d9d2";
}

/** Small PoE 2-style carved rune socket pip (glowing diamond when filled, recessed ring when empty). */
export function RuneSocketPip({
  rune,
  accentOf,
  filled,
  size = "sm",
}: {
  rune?: string;
  /** English rune name the colour is chosen by, when `rune` is translated */
  accentOf?: string;
  filled: boolean;
  size?: "sm" | "xs";
}) {
  const { t } = useI18n();
  const accent = runeAccent(accentOf ?? rune);
  const outer = size === "sm" ? "h-3.5 w-3.5" : "h-3 w-3";
  if (!filled) {
    return (
      <span
        aria-label={t("item.empty_socket")}
        className={`inline-flex ${outer} items-center justify-center rounded-full border border-[#6e5c4e]/85 bg-[#090708]/90 shadow-[inset_0_1px_2px_rgba(0,0,0,0.9)]`}
      >
        <span className="h-1 w-1 rotate-45 border border-[#4c3e34]/80" />
      </span>
    );
  }
  return (
    <span
      aria-label={rune ? t("item.rune", { name: rune }) : t("item.sockets")}
      className={`inline-flex ${outer} items-center justify-center rounded-full border bg-[#120e12]/95`}
      style={{
        borderColor: accent,
        boxShadow: `0 0 7px ${accent}88, inset 0 0 4px ${accent}55`,
      }}
    >
      <span
        className="h-1.5 w-1.5 rotate-45 rounded-[1px]"
        style={{
          backgroundColor: accent,
          boxShadow: `0 0 4px ${accent}`,
        }}
      />
    </span>
  );
}

interface ItemHoverCardProps {
  item: MobalyticsItem;
  rating?: ItemRating;
  box: DOMRect;
  board?: DOMRect;
}

function Lines({ lines, color }: { lines: string[]; color: string }) {
  return (
    <div className={color}>
      {lines.map((line, i) => (
        <div key={i}>{line}</div>
      ))}
    </div>
  );
}

function HoverCardHeader({
  item,
  ratingLabel,
  localizedName,
}: {
  item: MobalyticsItem;
  ratingLabel?: string | null;
  localizedName: string;
}) {
  const { ts } = useI18n();
  const showEnglish = localizedName.toLowerCase() !== item.name.toLowerCase();
  return (
    <div className="flex items-start justify-between gap-3">
      <div className="min-w-0">
        <div className={`text-[13px] font-semibold ${item.is_unique ? "text-[#f29f4b]" : "text-[#f2de9b]"}`}>
          {localizedName}
        </div>
        {showEnglish && <div className="text-[10.5px] text-[#8a7672]">({item.name})</div>}
        <div className="text-[#a5928c]">
          {ts(item.slot_label)} • {ts(item.rarity)}
        </div>
      </div>
      {ratingLabel && (
        <span className="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-bold" style={ratingColors(ratingLabel)}>
          {ts(ratingLabel)}
        </span>
      )}
    </div>
  );
}

function HoverSocketsBlock({
  runes,
  runeMods,
  emptySockets,
  locName,
  locStat,
}: {
  runes: string[];
  runeMods: string[];
  emptySockets: number;
  locName: (s: string) => string;
  locStat: (s: string) => string;
}) {
  const { t } = useI18n();
  return (
    <div className="space-y-1 border-t border-[#2c1d16] pt-2 text-[#c9a3e6]">
      {runes.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          {runes.map((rune, i) => (
            <span key={i} className="inline-flex items-center gap-1.5 font-medium" style={{ color: runeAccent(rune) }}>
              <RuneSocketPip rune={locName(rune)} accentOf={rune} filled size="xs" />
              <span>{locName(rune)}</span>
            </span>
          ))}
        </div>
      )}
      {runeMods.length > 0 && <Lines lines={runeMods.map(locStat)} color="text-[#d6b7ef]" />}
      {emptySockets > 0 && (
        <div className="flex items-center gap-1.5 text-[11px] text-[#9b8a82]">
          {Array.from({ length: emptySockets }).map((_, i) => (
            <RuneSocketPip key={i} filled={false} size="xs" />
          ))}
          <span>
            {emptySockets === 1 ? t("item.empty_socket") : t("item.empty_sockets", { count: emptySockets })}
          </span>
        </div>
      )}
    </div>
  );
}

function modTypeColor(modType: string | null | undefined): string {
  if (modType === "Prefix") return "#e2b35c";
  return modType ? "#7fb6e6" : "#8a7a5a";
}

function RatingImpactSection({ impact }: { impact: ItemRating["impact"] }) {
  const { t, ts } = useI18n();
  if (impact === null) {
    return <div className="text-[#8a7a5a]">{t("item.no_calc")}</div>;
  }
  if (impact.length === 0) {
    return <div className="text-[#8a7a5a]">{t("item.no_change")}</div>;
  }
  return (
    <div className="flex flex-wrap gap-x-3 text-[#a99577]">
      {impact.map((change) => (
        <span key={change.label}>
          {ts(change.label)}{" "}
          <span className={change.text.startsWith("-") ? "font-bold text-[#ef8f72]" : "font-bold text-[#86d996]"}>
            {change.text}
          </span>
        </span>
      ))}
    </div>
  );
}

function RatingDetails({
  item,
  locStat,
}: {
  item: ItemRating;
  locStat: (s: string) => string;
}) {
  const { t, ts } = useI18n();
  return (
    <div className="space-y-2.5 border-t border-[#2c1d16] pt-2.5 text-[11px]">
      <div className="text-[#c3b092]">
        {item.reasons.map((reason) => (
          <div key={reason}>{ts(reason, (line) => line.split(" / ").map(locStat).join(" / "))}</div>
        ))}
      </div>
      {item.mods.length > 0 && (
        <div>
          {item.mods.map((mod, i) => (
            <div key={i} className="flex gap-2 text-[#e8dcc8]">
              <span className="w-16 shrink-0 font-bold" style={{ color: modTypeColor(mod.type) }}>
                {mod.type ? `${ts(mod.type)} T${mod.tier}` : t("item.no_tier")}
              </span>
              <span>{mod.lines.map(locStat).join(" / ")}</span>
            </div>
          ))}
        </div>
      )}
      <div>
        <div className="font-bold text-[#e58a6a]">{t("item.if_removed")}</div>
        <RatingImpactSection impact={item.impact} />
      </div>
    </div>
  );
}

function HoverCardBody({
  item,
  mods,
  runes,
  runeMods,
  totalSockets,
  emptySockets,
  rating,
  locName,
  locStat,
}: {
  item: MobalyticsItem;
  mods: string[];
  runes: string[];
  runeMods: string[];
  totalSockets: number;
  emptySockets: number;
  rating?: ItemRating;
  locName: (s: string) => string;
  locStat: (s: string) => string;
}) {
  const showSockets = totalSockets > 0 || runes.length > 0 || runeMods.length > 0;
  return (
    <>
      {item.stats.length > 0 && <Lines lines={item.stats.map(locStat)} color="text-[#cfc3bc]" />}
      {mods.length > 0 && <Lines lines={mods.map(locStat)} color="text-[#9ec4e6]" />}
      {showSockets && (
        <HoverSocketsBlock
          runes={runes}
          runeMods={runeMods}
          emptySockets={emptySockets}
          locName={locName}
          locStat={locStat}
        />
      )}
      {rating && <RatingDetails item={rating} locStat={locStat} />}
    </>
  );
}

/** Stats of the hovered item and, once rated, why it got its rating. */
export default function ItemHoverCard({ item, rating, box, board }: ItemHoverCardProps) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [top, setTop] = useState(box.top);

  useLayoutEffect(() => {
    const height = ref.current?.offsetHeight ?? 0;
    setTop(Math.max(CARD_MARGIN, Math.min(box.top, window.innerHeight - height - CARD_MARGIN)));
  }, [item, rating, box]);

  const { own, runeMods, runes, totalSockets, emptySockets } = splitMods(item);
  const ratedLines = useMemo(() => rating?.mods.flatMap((m) => m.lines) ?? [], [rating]);
  const rated = useMemo(() => new Set(ratedLines), [ratedLines]);
  const mods = useMemo(() => own.filter((m) => !rated.has(m)), [own, rated]);

  const namesToLocalize = useMemo(() => [item.name, ...runes].filter(Boolean), [item.name, runes]);
  const statsToLocalize = useMemo(
    () => [...item.stats, ...mods, ...runeMods, ...ratedLines],
    [item.stats, mods, runeMods, ratedLines]
  );
  const { locName, locStat } = useLocalizedGameTexts(namesToLocalize, statsToLocalize);

  return (
    <div
      ref={ref}
      role="tooltip"
      className="pointer-events-none fixed z-[60] space-y-2.5 rounded-lg border border-[#3a2a1a] bg-[#0a0708] p-3.5 text-[12px] leading-relaxed shadow-[0_18px_48px_rgba(0,0,0,0.82)]"
      style={{ left: cardLeft(box, board), top, width: CARD_WIDTH }}
    >
      <HoverCardHeader item={item} ratingLabel={rating?.rating} localizedName={locName(item.name)} />
      <HoverCardBody
        item={item}
        mods={mods}
        runes={runes}
        runeMods={runeMods}
        totalSockets={totalSockets}
        emptySockets={emptySockets}
        rating={rating}
        locName={locName}
        locStat={locStat}
      />
    </div>
  );
}
