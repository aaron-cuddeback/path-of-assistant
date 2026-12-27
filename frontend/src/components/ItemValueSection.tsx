"use client";

import { useEffect, useRef, useState } from "react";
import { Coins, ExternalLink, Loader2 } from "lucide-react";
import { type ItemPriceResult, type OverlayItemValue, checkItemPrice } from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { type MessageKey, errorText } from "@/lib/translate";

const VERDICTS: Record<OverlayItemValue["verdict"], { label: MessageKey; cls: string }> = {
  keep: { label: "value.keep", cls: "border-emerald-500/45 bg-emerald-500/15 text-emerald-300" },
  check: { label: "value.check", cls: "border-[#dfba78]/45 bg-[#dfba78]/15 text-[#f2d291]" },
  sell: { label: "value.sell", cls: "border-zinc-500/40 bg-zinc-500/15 text-zinc-200" },
};

interface ItemValueSectionProps {
  value: OverlayItemValue;
  /** The copied text: what the price check searches for. */
  rawText: string;
}

function useItemPriceLookup(rawText: string) {
  const [price, setPrice] = useState<ItemPriceResult | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const currentItem = useRef(rawText);

  useEffect(() => {
    currentItem.current = rawText;
    setPrice(null);
    setError("");
    setChecking(false);
  }, [rawText]);

  const handlePrice = async () => {
    setChecking(true);
    setError("");
    try {
      const result = await checkItemPrice(rawText);
      if (currentItem.current !== rawText) return;
      setPrice(result);
      if (result.error) setError(errorText("value.price_failed", result.message));
    } catch (err) {
      if (currentItem.current === rawText) setError(errorText("value.price_failed", err));
    } finally {
      if (currentItem.current === rawText) setChecking(false);
    }
  };

  return { price, checking, error, handlePrice };
}

function ValueModList({
  mods,
  locStat,
}: {
  mods: OverlayItemValue["mods"];
  locStat: (s: string) => string;
}) {
  const { t } = useI18n();
  if (mods.length === 0) return null;
  return (
    <ul className="mt-2 space-y-0.5 text-[11px]">
      {mods.map((mod, idx) => {
        const tierTitle = mod.tier
          ? t("value.tier_of", { tier: mod.tier, max: mod.tiers ?? 0 })
          : t("value.tier_unknown");
        const tierTone = mod.good
          ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-300"
          : "border-[#2d1a1c] bg-[#0c0607] text-[#8f7c77]";
        return (
          <li key={idx} className="flex items-start gap-1.5 leading-snug">
            <span
              title={tierTitle}
              className={`w-8 shrink-0 rounded border text-center font-mono text-[10px] ${tierTone}`}
            >
              {mod.tier ? `T${mod.tier}` : "T?"}
            </span>
            <span className={mod.fits ? "text-[#9eb4e8]" : "text-[#8f7c77]"}>
              {mod.lines.map(locStat).join(" · ")}
              {!mod.fits && <span className="italic"> ({t("value.no_fit")})</span>}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function PriceQuoteBlock({ price }: { price: ItemPriceResult }) {
  const { lang, t } = useI18n();
  const amount = (n: number, currency: string) => `${n.toLocaleString(lang)} ${currency}`;
  const hasPrices = Boolean(price.price && price.cheapest_price);
  return (
    <div className="mt-2 text-[11.5px] leading-snug text-[#d6c9bf]" data-price>
      {hasPrices && price.price && price.cheapest_price ? (
        <>
          <strong className="font-mono text-[#f3cf88]">
            {t("value.price_cheapest", {
              price: amount(price.cheapest_price.amount, price.cheapest_price.currency),
            })}
          </strong>{" "}
          {t("value.price_median", {
            price: amount(price.price.median, price.price.currency),
            n: price.price.listings,
          })}
          {price.reliability?.low_confidence && (
            <span className="block text-amber-200">{t("value.price_unsure")}</span>
          )}
        </>
      ) : (
        t("value.price_none")
      )}
      <span className="block text-[10px] text-[#8a7671]">{t("value.price_note")}</span>
    </div>
  );
}

function ValuePriceControls({
  priceCheck,
  rawText,
}: {
  priceCheck: boolean;
  rawText: string;
}) {
  const { t } = useI18n();
  const { price, checking, error, handlePrice } = useItemPriceLookup(rawText);
  return (
    <>
      {priceCheck && (
        <button
          type="button"
          onClick={handlePrice}
          disabled={checking}
          className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-[#5c392a] bg-[#1b0f11] px-2.5 py-1 text-[11px] font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
        >
          {checking ? <Loader2 className="h-3 w-3 animate-spin" /> : <Coins className="h-3 w-3" />}
          {t("value.price_button")}
        </button>
      )}
      {price && !price.error && <PriceQuoteBlock price={price} />}
      {error && <div className="mt-2 text-[11px] leading-snug text-rose-200">{error}</div>}
      {price?.url && (
        <a
          href={price.url}
          target="_blank"
          rel="noreferrer"
          className="mt-1 inline-flex items-center gap-1 text-[11px] text-[#dfba78] hover:underline"
        >
          <ExternalLink className="h-3 w-3" />
          {t("value.price_link")}
        </a>
      )}
    </>
  );
}

/** Whether the copied item suits some other build: mod tiers, keep or sell, and a price on click. */
export default function ItemValueSection({ value, rawText }: ItemValueSectionProps) {
  const { t } = useI18n();
  const { locStat } = useLocalizedGameTexts([], value.mods.flatMap((m) => m.lines));
  const verdict = VERDICTS[value.verdict];
  const fits = value.fits.map((build) => t(`value.fit_${build}`)).join(", ");

  return (
    <div className="rounded-lg border border-[#352022] bg-[#110809] p-2.5" data-item-value={value.verdict}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[10.5px] font-semibold uppercase tracking-wider text-[#b7a39c]">
          {t("value.title")}
        </span>
        <span className={`rounded border px-2 py-0.5 text-[11px] font-semibold ${verdict.cls}`}>
          {t(verdict.label)}
        </span>
      </div>
      <p className="mt-1.5 text-[11.5px] leading-snug text-[#d6c9bf]">
        {t(`value.reason_${value.reason}`)}
        {fits && <span className="block text-[#c9a86a]">{t("value.suits", { builds: fits })}</span>}
      </p>
      <ValueModList mods={value.mods} locStat={locStat} />
      <ValuePriceControls priceCheck={value.price_check} rawText={rawText} />
      {value.mods.length > 0 && (
        <p className="mt-2 text-[10px] leading-snug text-[#8a7671]">{t("value.note")}</p>
      )}
    </div>
  );
}
