"use client";

import { useEffect, useRef, useState } from "react";
import { Calculator, Check, ClipboardPaste, X } from "lucide-react";
import {
  OverlayComparisonResult,
  OverlayLocalChangeResponse,
  ParsedPoEItem,
  compareOverlayItem,
  parsePoE2Items,
} from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { errorText } from "@/lib/translate";
import ItemEquipPanel from "./ItemEquipPanel";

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

export default function ItemPasteModal({
  isOpen,
  onClose,
  onInsert,
  buildSessionId,
  onEquipped,
  onAskAI,
  askAIDisabled,
}: ItemPasteModalProps) {
  const { t, ts } = useI18n();
  const [rawText, setRawText] = useState("");
  const [parsed, setParsed] = useState<ParsedPoEItem[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [comparison, setComparison] = useState<OverlayComparisonResult | null>(null);
  const [comparedText, setComparedText] = useState("");
  // Bumped whenever a running request no longer belongs to what is on screen
  const requestRef = useRef(0);
  const { locName } = useLocalizedGameTexts(
    (parsed ?? []).flatMap((item) => [item.name, item.base_type]).filter((name): name is string => Boolean(name)),
    []
  );

  // The build can change while the dialog is closed or another session is opened
  useEffect(() => {
    requestRef.current += 1;
    setComparison(null);
    setLoading(false);
  }, [isOpen, buildSessionId]);

  if (!isOpen) return null;

  const handlePreview = async (slot?: string) => {
    const text = rawText.trim();
    if (!text) return;
    const request = ++requestRef.current;
    setLoading(true);
    setError(null);
    try {
      const items = await parsePoE2Items(text);
      if (request !== requestRef.current) return;
      if (items.length === 0) {
        setError(
          t("paste.invalid")
        );
      }
      setParsed(items);
      if (items.length === 1) {
        const res = await compareOverlayItem(text, {
          sessionId: buildSessionId,
          slotOverride: slot,
          withoutBuild: !buildSessionId,
        });
        if (request !== requestRef.current) return;
        setComparedText(text);
        // Without a build only the item's worth to other builds is new; a gem keeps the plain preview
        if (buildSessionId || res.comparison.item_value) setComparison(res.comparison);
      }
    } catch (err) {
      if (request !== requestRef.current) return;
      setError(errorText("err.parse", err));
    } finally {
      if (request === requestRef.current) setLoading(false);
    }
  };

  const handleInsert = () => {
    if (!rawText.trim()) return;
    onInsert(rawText.trim());
    setRawText("");
    setParsed(null);
    setError(null);
    onClose();
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm">
      <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-lg border border-[#4f2428] bg-[#0d0809] shadow-[0_24px_64px_rgba(0,0,0,0.88)]">
        <div className="flex items-center justify-between border-b border-[#2a1618] px-5 py-4">
          <div className="flex items-center gap-2.5">
            <ClipboardPaste className="h-5 w-5 text-[#dfba78]" />
            <div>
              <h2 className="font-display text-base font-semibold text-[#f3e9dc]">
                {t("paste.title")}
              </h2>
              <p className="text-xs text-[#9c8985]">
                {t("paste.body")}
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded p-1.5 text-[#9c8985] transition hover:bg-[#1d1012] hover:text-[#f3e9dc]"
            aria-label={t("settings.close")}
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="space-y-4 p-5">
          <textarea
            value={rawText}
            onChange={(e) => {
              setRawText(e.target.value);
              requestRef.current += 1;
              setLoading(false);
              setParsed(null);
              setComparison(null);
              setError(null);
            }}
            rows={8}
            placeholder={`Item Class: Bows\nRarity: Rare\nStorm Song\nDualstring Bow\n--------\nPhysical Damage: 80-160 (augmented)\nAttacks per Second: 1.50\n...`}
            className="w-full rounded border border-[#3a1e20] bg-[#070506] p-3 font-mono text-xs text-[#e6ddd4] placeholder:text-[#695552] focus:border-[#9a2c2c] focus:outline-none"
          />

          {error && (
            <div className="rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 py-2 text-xs text-[#f2a7a7]">
              {error}
            </div>
          )}

          {parsed && parsed.length > 0 && !comparison && (
            <div className="space-y-2.5 rounded border border-[#4a2225] bg-[#090607] p-3.5">
              <div className="flex items-center gap-1.5 text-xs font-medium text-[#dfba78]">
                <Check className="h-4 w-4" />
                {t("paste.computed", { n: parsed.length })}
              </div>
              <div className="grid gap-2.5 sm:grid-cols-2">
                {parsed.map((item, idx) => (
                  <div
                    key={idx}
                    className="rounded border border-[#331a1c] bg-[#120a0b] p-3 text-xs"
                  >
                    <div className="font-semibold text-[#dfba78]">
                      {locName(item.name || item.base_type || "")}
                    </div>
                    <div className="text-[#9e8c88]">
                      {ts(item.rarity || "")} {locName(item.base_type || "")}{" "}
                      {item.item_level ? `• ${ts("Item Level")} ${item.item_level}` : ""}
                    </div>
                    {item.dps && (
                      <div className="mt-2 grid grid-cols-2 gap-1 font-mono text-[11px] text-[#e6ddd4]">
                        <div>{t("paste.total_dps", { n: item.dps.total_dps })}</div>
                        <div>pDPS: {item.dps.physical_dps}</div>
                        <div>eDPS: {item.dps.elemental_dps}</div>
                        <div>APS: {item.dps.attacks_per_second}</div>
                      </div>
                    )}
                    {item.resistances && (
                      <div className="mt-1.5 font-mono text-[11px] text-[#dfba78]">
                        {t("paste.total_res", { n: item.resistances.total_elemental_res ?? 0 })}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {comparison && (
            <ItemEquipPanel
              rawText={comparedText}
              comparison={comparison}
              busy={loading}
              onComparisonChange={setComparison}
              onSelectSlot={handlePreview}
              onClear={() => {
                requestRef.current += 1;
                setLoading(false);
                setComparison(null);
                setParsed(null);
                setRawText("");
              }}
              onEquipped={onEquipped}
              onAskAI={(c) => {
                onClose();
                onAskAI(c);
              }}
              askAIDisabled={askAIDisabled}
            />
          )}
          {buildSessionId && parsed && parsed.length > 1 && (
            <div className="text-xs text-[#a69590]">
              {t("paste.one_at_a_time")}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-end gap-2.5">
            <button
              type="button"
              onClick={() => handlePreview()}
              disabled={loading || !rawText.trim()}
              className="inline-flex items-center gap-1.5 rounded border border-[#4a2225] bg-[#190e10] px-3.5 py-2 text-xs font-medium text-[#dfba78] transition hover:border-[#9a2c2c] disabled:opacity-50"
            >
              <Calculator className="h-3.5 w-3.5" />
              {t(loading ? "paste.calculating" : buildSessionId ? "paste.compare" : "paste.preview")}
            </button>
            <button
              type="button"
              onClick={handleInsert}
              disabled={!rawText.trim()}
              className="inline-flex items-center gap-1.5 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-4 py-2 text-xs font-semibold text-white shadow-[0_0_14px_rgba(181,53,53,0.3)] transition hover:brightness-110 disabled:opacity-50"
            >
              {t("advice.add_chat")}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
