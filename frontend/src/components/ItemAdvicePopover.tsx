"use client";

import { type ReactNode, type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Check, ExternalLink, Loader2, MessageSquare, Minus, Sparkles, X } from "lucide-react";
import {
  type GuideSlot,
  type ItemUpgrade,
  type MobalyticsItem,
  findItemUpgrade,
  openTradeLink,
} from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { type MessageKey, errorText } from "@/lib/translate";
import { CARD_MARGIN, CARD_WIDTH, cardLeft } from "./ItemHoverCard";

/** Slots PoB2 can calculate an upgrade for (not flasks and charms) */
const CALCULATED_SLOTS = new Set([
  "mainHand",
  "offHand",
  "mainHandSwap",
  "offHandSwap",
  "mainHandSet3",
  "offHandSet3",
  "helmet",
  "body",
  "gloves",
  "boots",
  "amulet",
  "belt",
  "leftRing",
  "rightRing",
  "extraRing",
]);

/** Translates mod lines that the server joined with " / ". */
const joinedLines = (locStat: (line: string) => string) => (text: string) =>
  text.split(" / ").map(locStat).join(" / ");

function Card({ title, tone = "", children }: { title: ReactNode; tone?: string; children: ReactNode }) {
  return (
    <section className={`rounded-lg border bg-[#0f0b0a] px-4 py-3.5 ${tone || "border-[#33211b]"}`}>
      <h3 className={`mb-2.5 text-[13px] font-semibold ${tone ? "text-[#86d996]" : "text-[#a5928c]"}`}>
        {title}
      </h3>
      {children}
    </section>
  );
}

function UpgradeCompareList({ rows }: { rows: ItemUpgrade["compare"] }) {
  const { lang, ts } = useI18n();
  return (
    <div className="mt-2.5 space-y-0.5 border-t border-[#33211b] pt-2.5">
      {rows.map((row) => {
        const percent = / res$| %$/.test(row.label) ? "%" : "";
        const tone = row.target > row.now ? "text-[#86d996]" : "text-[#ef8f72]";
        return (
          <div key={row.label} className="flex justify-between gap-3">
            <span>{ts(row.label.replace(/ %$/, ""))}</span>
            <span className="tabular-nums">
              {row.now.toLocaleString(lang)}
              {percent} →{" "}
              <span className={`font-semibold ${tone}`}>
                {row.target.toLocaleString(lang)}
                {percent}
              </span>
            </span>
          </div>
        );
      })}
    </div>
  );
}

function WeightedTradeLink({ url }: { url: string }) {
  const { t } = useI18n();
  return (
    <div className="mt-2.5 border-t border-[#33211b] pt-2 text-xs text-[#a5928c]">
      <a
        href={url}
        onClick={(e) => void openTradeLink(e, url)}
        target="_blank"
        rel="noopener noreferrer"
        className="mb-0.5 inline-flex items-center gap-1 text-[#ecc987] underline-offset-2 hover:underline"
      >
        {t("advice.find_weighted")}
        <ExternalLink className="h-3 w-3" />
      </a>
      <div>{t("trade.pob2_weighted")}</div>
    </div>
  );
}

function UpgradeTradeActions({
  upgrade,
  adviceText,
}: {
  upgrade: ItemUpgrade;
  adviceText: string;
}) {
  const { t } = useI18n();
  const isWait = upgrade.advice.action === "wait";
  const actionLabel = isWait
    ? t("advice.wait", { n: upgrade.advice.level ?? "" })
    : t("advice.buy");
  const tradeUrl = upgrade.trade_url;
  return (
    <>
      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2">
        {tradeUrl && (
          <a
            href={tradeUrl}
            onClick={(e) => void openTradeLink(e, tradeUrl)}
            target="_blank"
            rel="noopener noreferrer"
            title={t("trade.by_mods")}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#6b5230] px-3 py-1.5 font-medium text-[#ecc987] transition hover:border-[#dfba78]"
          >
            {t("advice.find")}
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        )}
        <span className={isWait ? "text-[#f0a35c]" : "text-[#a5928c]"} title={adviceText}>
          {actionLabel}
        </span>
      </div>
      {tradeUrl && <div className="mt-1.5 text-xs text-[#a5928c]">{t("trade.by_mods")}</div>}
      {upgrade.weighted_trade_url && <WeightedTradeLink url={upgrade.weighted_trade_url} />}
      {isWait && <div className="mt-1.5 text-xs text-[#a5928c]">{adviceText}</div>}
    </>
  );
}

function ReplaceCard({ upgrade }: { upgrade: ItemUpgrade }) {
  const { t, ts } = useI18n();
  const adviceLines: string[] = [];
  ts(upgrade.advice.text, (text) => {
    adviceLines.push(...text.split(" / "));
    return text;
  });
  const { locStat } = useLocalizedGameTexts(
    [],
    [...upgrade.mods.flatMap((mod) => mod.lines), ...adviceLines]
  );
  const adviceText = ts(upgrade.advice.text, joinedLines(locStat));
  return (
    <Card title={t("advice.replace")} tone="border-[#3f6b47]">
      <div className="mb-0.5 text-[#a5928c]">{t("advice.with_mods")}</div>
      {upgrade.mods.map((mod) => (
        <div key={mod.lines.join()}>{mod.lines.map(locStat).join(" / ")}</div>
      ))}
      <UpgradeCompareList rows={upgrade.compare} />
      <UpgradeTradeActions upgrade={upgrade} adviceText={adviceText} />
    </Card>
  );
}

export const HAVE: Record<"yes" | "partly" | "no" | "unknown", { icon: ReactNode; label: MessageKey }> = {
  yes: { icon: <Check className="h-3.5 w-3.5 shrink-0 text-[#86d996]" />, label: "have.yes" },
  partly: { icon: <Minus className="h-3.5 w-3.5 shrink-0 text-[#f0a35c]" />, label: "have.partly" },
  no: { icon: <X className="h-3.5 w-3.5 shrink-0 text-[#ef8f72]" />, label: "have.no" },
  unknown: { icon: <span className="block h-1 w-1 rounded-full bg-[#a5928c]" />, label: "have.unknown" },
};

function GuideCard({ guide, title }: { guide: GuideSlot; title: string }) {
  const { t, ts } = useI18n();
  const { locName, locStat } = useLocalizedGameTexts(
    [guide.unique, guide.base].filter((name): name is string => Boolean(name)),
    guide.wants.map((want) => want.text)
  );
  return (
    <Card title={title}>
      {guide.from_level !== null && (
        <div className="mb-1 text-[#f0a35c]">{t("advice.from_level", { n: guide.from_level })}</div>
      )}
      {guide.unique && (
        <div className="font-medium text-[#f29f4b]">
          {locName(guide.unique)}
          {guide.wearing_unique && <span className="font-normal text-[#86d996]"> ({ts("Equipped")})</span>}
        </div>
      )}
      {guide.base && <div className="font-medium">{locName(guide.base)}</div>}
      {guide.wants.length > 0 && (
        <ul className="mt-1 space-y-0.5">
          {guide.wants.map((want, i) => (
            <li key={i} className="flex items-start gap-2" title={t(HAVE[want.have].label)}>
              <span
                className="flex h-[21px] w-3.5 shrink-0 items-center justify-center"
                aria-label={t(HAVE[want.have].label)}
              >
                {HAVE[want.have].icon}
              </span>
              {locStat(want.text)}
            </li>
          ))}
        </ul>
      )}
      {guide.notes.length > 0 && (
        <div className="mt-2 space-y-1 text-xs text-[#a5928c]">
          {guide.notes.map((note, i) => (
            <p key={i}>{note}</p>
          ))}
        </div>
      )}
    </Card>
  );
}

function usePopoverPosition(box: DOMRect, ref: RefObject<HTMLDivElement | null>): number {
  const [top, setTop] = useState(box.top);
  useLayoutEffect(() => {
    const fit = () => {
      const height = ref.current?.offsetHeight ?? 0;
      setTop(Math.max(CARD_MARGIN, Math.min(box.top, window.innerHeight - height - CARD_MARGIN)));
    };
    fit();
    const observer = new ResizeObserver(fit);
    if (ref.current) observer.observe(ref.current);
    return () => observer.disconnect();
  }, [box, ref]);
  return top;
}

function usePopoverDismiss(ref: RefObject<HTMLDivElement | null>, onClose: () => void): void {
  useEffect(() => {
    const onPointerDown = (e: PointerEvent) => {
      if (e.target instanceof Node && !ref.current?.contains(e.target)) onClose();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onClose);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onClose);
    };
  }, [ref, onClose]);
}

function AdviceOutcome({
  error,
  calculated,
  inactiveSet,
  upgrade,
}: {
  error: string | null;
  calculated: boolean;
  inactiveSet?: boolean;
  upgrade: ItemUpgrade | null | undefined;
}) {
  const { t } = useI18n();
  if (error) return <p className="text-[#f0a35c]">{error}</p>;
  if (!calculated) return <p className="text-[#a5928c]">{t("advice.flask")}</p>;
  if (inactiveSet) {
    return <p className="text-[#a5928c]">{t("advice.inactive_set", { sync: t("nav.sync_pob") })}</p>;
  }
  if (upgrade === undefined) {
    return (
      <p className="flex items-center gap-2 text-[#a5928c]">
        <Loader2 className="h-3.5 w-3.5 animate-spin" /> {t("advice.trying")}
      </p>
    );
  }
  return upgrade ? <ReplaceCard upgrade={upgrade} /> : <p className="text-[#a5928c]">{t("advice.none")}</p>;
}

interface ItemAdvicePopoverProps {
  item: MobalyticsItem;
  box: DOMRect;
  board?: DOMRect;
  sessionId: string | null;
  guide?: GuideSlot;
  swapGuide?: GuideSlot;
  /** A weapon of a set PoB2 is not calculating with */
  inactiveSet?: boolean;
  onAsk: () => void;
  onClose: () => void;
}

function useItemUpgradeSuggestion(
  slot: string,
  sessionId: string | null,
  calculated: boolean,
  inactiveSet?: boolean
) {
  const [asked, setAsked] = useState(false);
  const [upgrade, setUpgrade] = useState<ItemUpgrade | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);

  const suggest = async () => {
    setAsked(true);
    setError(null);
    if (!calculated || inactiveSet || !sessionId) return;
    try {
      setUpgrade(await findItemUpgrade(sessionId, slot));
    } catch (err) {
      setError(errorText("err.advice", err));
    }
  };

  return { asked, upgrade, error, suggest };
}

/** Opens beside a clicked item. Advice is only looked up, and shown, when the player asks for it. */
export default function ItemAdvicePopover(props: ItemAdvicePopoverProps) {
  const { item, box, board, sessionId, guide, swapGuide, inactiveSet, onClose } = props;
  const { t, ts } = useI18n();
  const { locName } = useLocalizedGameTexts([item.name], []);
  const ref = useRef<HTMLDivElement | null>(null);
  const top = usePopoverPosition(box, ref);
  usePopoverDismiss(ref, onClose);

  const calculated = CALCULATED_SLOTS.has(item.slot);
  const { asked, upgrade, error, suggest } = useItemUpgradeSuggestion(
    item.slot,
    sessionId,
    calculated,
    inactiveSet
  );

  return (
    <div
      ref={ref}
      role="dialog"
      aria-label={t("advice.label", { name: locName(item.name) })}
      className="fixed z-[60] space-y-2.5 overflow-y-auto rounded-lg border border-[#3a2a1a] bg-[#0a0708] p-3.5 text-[13px] leading-[1.55] text-[#ddd2c6] shadow-[0_18px_48px_rgba(0,0,0,0.82)]"
      style={{
        left: cardLeft(box, board),
        top,
        width: CARD_WIDTH,
        maxWidth: `calc(100vw - ${2 * CARD_MARGIN}px)`,
        maxHeight: `calc(100vh - ${2 * CARD_MARGIN}px)`,
      }}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className={`font-semibold ${item.is_unique ? "text-[#f29f4b]" : "text-[#f2de9b]"}`}>
            {locName(item.name)}
          </div>
          <div className="text-xs text-[#a5928c]">{ts(item.slot_label)}</div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label={t("settings.close")}
          className="rounded p-0.5 text-[#a5928c] hover:text-white"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="flex flex-wrap gap-2">
        {!asked && (
          <button
            type="button"
            onClick={() => void suggest()}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#6b5230] bg-[#18110a] px-3 py-1.5 font-medium text-[#ecc987] transition hover:border-[#dfba78]"
          >
            <Sparkles className="h-3.5 w-3.5" /> {t("advice.suggest")}
          </button>
        )}
        <button
          type="button"
          onClick={props.onAsk}
          className="inline-flex items-center gap-1.5 rounded-md border border-[#3a2224] px-3 py-1.5 text-[#c9bcb0] transition hover:border-[#6b5230]"
        >
          <MessageSquare className="h-3.5 w-3.5" /> {t("advice.add_chat")}
        </button>
      </div>

      {asked && (
        <>
          <AdviceOutcome
            error={error}
            calculated={calculated}
            inactiveSet={inactiveSet}
            upgrade={upgrade}
          />
          {guide && <GuideCard guide={guide} title={t("advice.guide")} />}
          {swapGuide && <GuideCard guide={swapGuide} title={t("advice.guide_set2")} />}
        </>
      )}
    </div>
  );
}
