"use client";

import { useEffect, useRef, useState } from "react";
import { Calculator, Check, ClipboardPaste } from "lucide-react";
import {
  type OverlayComparisonResult,
  type OverlayLocalChangeResponse,
  type ParsedPoEItem,
  compareOverlayItem,
  parsePoE2Items,
} from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { errorText } from "@/lib/translate";
import ItemEquipPanel from "./ItemEquipPanel";
import { ErrorAlertBanner, ModalDialogFrame } from "./MobalyticsPanel";

interface ItemPasteModalProps {
  isOpen: boolean;
  onClose: () => void;
  onInsert: (rawItemText: string) => void;
  /** Session whose loaded build a single item is compared against; null when there is no build. */
  buildSessionId: string | null;
  onEquipped: (result: OverlayLocalChangeResponse) => void;
  onAskAI: (comparison: OverlayComparisonResult) => void;
  askAIDisabled: boolean;
}

const PASTE_PLACEHOLDER = `Item Class: Bows\nRarity: Rare\nStorm Song\nDualstring Bow\n--------\nPhysical Damage: 80-160 (augmented)\nAttacks per Second: 1.50\n...`;

function ParsedItemDpsGrid({ dps }: { dps: NonNullable<ParsedPoEItem["dps"]> }) {
  const { t } = useI18n();
  return (
    <div className="mt-2 grid grid-cols-2 gap-1 font-mono text-[11px] text-[#e6ddd4]">
      <div>{t("paste.total_dps", { n: dps.total_dps })}</div>
      <div>pDPS: {dps.physical_dps}</div>
      <div>eDPS: {dps.elemental_dps}</div>
      <div>APS: {dps.attacks_per_second}</div>
    </div>
  );
}

function itemDisplayName(item: ParsedPoEItem): string {
  if (item.name) return item.name;
  return item.base_type ?? "";
}

function ParsedItemCard({
  item,
  locName,
}: {
  item: ParsedPoEItem;
  locName: (s: string) => string;
}) {
  const { t, ts } = useI18n();
  const ilvlSuffix = item.item_level ? `• ${ts("Item Level")} ${item.item_level}` : "";
  return (
    <div className="rounded border border-[#331a1c] bg-[#120a0b] p-3 text-xs">
      <div className="font-semibold text-[#dfba78]">{locName(itemDisplayName(item))}</div>
      <div className="text-[#9e8c88]">
        {ts(item.rarity ?? "")} {locName(item.base_type ?? "")} {ilvlSuffix}
      </div>
      {item.dps && <ParsedItemDpsGrid dps={item.dps} />}
      {item.resistances && (
        <div className="mt-1.5 font-mono text-[11px] text-[#dfba78]">
          {t("paste.total_res", { n: item.resistances.total_elemental_res ?? 0 })}
        </div>
      )}
    </div>
  );
}

function ParsedItemsPreview({
  parsed,
  locName,
}: {
  parsed: ParsedPoEItem[];
  locName: (s: string) => string;
}) {
  const { t } = useI18n();
  return (
    <div className="space-y-2.5 rounded border border-[#4a2225] bg-[#090607] p-3.5">
      <div className="flex items-center gap-1.5 text-xs font-medium text-[#dfba78]">
        <Check className="h-4 w-4" />
        {t("paste.computed", { n: parsed.length })}
      </div>
      <div className="grid gap-2.5 sm:grid-cols-2">
        {parsed.map((item, idx) => (
          <ParsedItemCard key={idx} item={item} locName={locName} />
        ))}
      </div>
    </div>
  );
}

async function runItemPreviewFetch(
  text: string,
  buildSessionId: string | null,
  slot?: string
): Promise<{ items: ParsedPoEItem[]; comparison: OverlayComparisonResult | null }> {
  const items = await parsePoE2Items(text);
  if (items.length !== 1) return { items, comparison: null };
  const res = await compareOverlayItem(text, {
    sessionId: buildSessionId,
    slotOverride: slot,
    withoutBuild: !buildSessionId,
  });
  const keepCmp = Boolean(buildSessionId || res.comparison.item_value);
  return { items, comparison: keepCmp ? res.comparison : null };
}

function useItemPasteController(
  isOpen: boolean,
  buildSessionId: string | null,
  invalidMsg: string
) {
  const [rawText, setRawText] = useState("");
  const [parsed, setParsed] = useState<ParsedPoEItem[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [comparison, setComparison] = useState<OverlayComparisonResult | null>(null);
  const [comparedText, setComparedText] = useState("");
  const requestRef = useRef(0);

  useEffect(() => {
    requestRef.current += 1;
    setComparison(null);
    setLoading(false);
  }, [isOpen, buildSessionId]);

  const updateRawText = (nextText: string) => {
    requestRef.current += 1;
    setRawText(nextText);
    setLoading(false);
    setParsed(null);
    setComparison(null);
    setError(null);
  };

  const handlePreview = async (slot?: string) => {
    const text = rawText.trim();
    if (!text) return;
    const req = ++requestRef.current;
    setLoading(true);
    setError(null);
    try {
      const out = await runItemPreviewFetch(text, buildSessionId, slot);
      if (req !== requestRef.current) return;
      if (out.items.length === 0) setError(invalidMsg);
      setParsed(out.items);
      setComparedText(text);
      if (out.comparison) setComparison(out.comparison);
    } catch (err) {
      if (req === requestRef.current) setError(errorText("err.parse", err));
    } finally {
      if (req === requestRef.current) setLoading(false);
    }
  };

  return { rawText, parsed, loading, error, comparison, setComparison, comparedText, updateRawText, clearAll: () => updateRawText(""), handlePreview };
}

function PasteResultsArea({
  ctrl,
  buildSessionId,
  locName,
  onEquipped,
  onAskAI,
  onClose,
  askAIDisabled,
}: {
  ctrl: ReturnType<typeof useItemPasteController>;
  buildSessionId: string | null;
  locName: (s: string) => string;
  onEquipped: (result: OverlayLocalChangeResponse) => void;
  onAskAI: (comparison: OverlayComparisonResult) => void;
  onClose: () => void;
  askAIDisabled: boolean;
}) {
  const { t } = useI18n();
  const items = ctrl.parsed ?? [];
  return (
    <>
      {items.length > 0 && !ctrl.comparison && (
        <ParsedItemsPreview parsed={items} locName={locName} />
      )}
      {ctrl.comparison && (
        <ItemEquipPanel
          rawText={ctrl.comparedText}
          comparison={ctrl.comparison}
          busy={ctrl.loading}
          onComparisonChange={ctrl.setComparison}
          onSelectSlot={(slot) => void ctrl.handlePreview(slot)}
          onClear={ctrl.clearAll}
          onEquipped={onEquipped}
          onAskAI={(c) => {
            onClose();
            onAskAI(c);
          }}
          askAIDisabled={askAIDisabled}
        />
      )}
      {buildSessionId && items.length > 1 && (
        <div className="text-xs text-[#a69590]">{t("paste.one_at_a_time")}</div>
      )}
    </>
  );
}

export default function ItemPasteModal({
  isOpen,
  onClose,
  onInsert,
  buildSessionId,
  onEquipped,
  onAskAI,
  askAIDisabled,
}: ItemPasteModalProps) {
  const { t } = useI18n();
  const ctrl = useItemPasteController(isOpen, buildSessionId, t("paste.invalid"));
  const itemNames = (ctrl.parsed ?? [])
    .flatMap((item) => [item.name, item.base_type])
    .filter((name): name is string => Boolean(name));
  const { locName } = useLocalizedGameTexts(itemNames, []);

  if (!isOpen) return null;

  const trimmed = ctrl.rawText.trim();
  const handleInsert = () => {
    if (!trimmed) return;
    onInsert(trimmed);
    ctrl.clearAll();
    onClose();
  };
  const idleKey = buildSessionId ? "paste.compare" : "paste.preview";
  const previewKey = ctrl.loading ? "paste.calculating" : idleKey;

  return (
    <ModalDialogFrame
      panelClassName="max-h-[90vh] max-w-2xl overflow-y-auto"
      icon={<ClipboardPaste className="h-5 w-5 text-[#dfba78]" />}
      title={t("paste.title")}
      subtitle={t("paste.body")}
      closeLabel={t("settings.close")}
      onClose={onClose}
    >
      <div className="space-y-4 p-5">
        <textarea
          value={ctrl.rawText}
          onChange={(e) => ctrl.updateRawText(e.target.value)}
          rows={8}
          placeholder={PASTE_PLACEHOLDER}
          className="w-full rounded border border-[#3a1e20] bg-[#070506] p-3 font-mono text-xs text-[#e6ddd4] placeholder:text-[#695552] focus:border-[#9a2c2c] focus:outline-none"
        />
        <ErrorAlertBanner message={ctrl.error} />
        <PasteResultsArea
          ctrl={ctrl}
          buildSessionId={buildSessionId}
          locName={locName}
          onEquipped={onEquipped}
          onAskAI={onAskAI}
          onClose={onClose}
          askAIDisabled={askAIDisabled}
        />
        <div className="flex flex-wrap items-center justify-end gap-2.5">
          <button
            type="button"
            onClick={() => void ctrl.handlePreview()}
            disabled={ctrl.loading || !trimmed}
            className="inline-flex items-center gap-1.5 rounded border border-[#4a2225] bg-[#190e10] px-3.5 py-2 text-xs font-medium text-[#dfba78] transition hover:border-[#9a2c2c] disabled:opacity-50"
          >
            <Calculator className="h-3.5 w-3.5" />
            {t(previewKey)}
          </button>
          <button
            type="button"
            onClick={handleInsert}
            disabled={!trimmed}
            className="inline-flex items-center gap-1.5 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-4 py-2 text-xs font-semibold text-white shadow-[0_0_14px_rgba(181,53,53,0.3)] transition hover:brightness-110 disabled:opacity-50"
          >
            {t("advice.add_chat")}
          </button>
        </div>
      </div>
    </ModalDialogFrame>
  );
}
