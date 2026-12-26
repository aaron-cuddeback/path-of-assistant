"use client";

import { useState } from "react";
import {
  ChatComparison,
  OverlayComparisonResult,
  OverlayLocalChangeResponse,
  compareOverlayItem,
} from "@/lib/api";
import { errorText } from "@/lib/translate";
import ItemEquipPanel from "./ItemEquipPanel";

interface ChatItemComparisonProps {
  card: ChatComparison;
  onEquipped: (result: OverlayLocalChangeResponse) => void;
  onAskAI: (comparison: OverlayComparisonResult) => void;
  askAIDisabled: boolean;
}

/** The comparison card of an item pasted into the chat, shown with the answer about it. */
export default function ChatItemComparison({
  card,
  onEquipped,
  onAskAI,
  askAIDisabled,
}: ChatItemComparisonProps) {
  const [comparison, setComparison] = useState(card.comparison);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const selectSlot = async (slot: string) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const res = await compareOverlayItem(card.raw_text, {
        sessionId: comparison.session_id,
        slotOverride: slot,
      });
      setComparison(res.comparison);
    } catch (err) {
      setError(errorText("err.compare", err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mb-3 rounded-lg border border-[#3a1e20] bg-[#0b0708] p-3">
      <ItemEquipPanel
        rawText={card.raw_text}
        comparison={comparison}
        busy={busy}
        onComparisonChange={setComparison}
        onSelectSlot={selectSlot}
        onEquipped={onEquipped}
        onAskAI={onAskAI}
        askAIDisabled={askAIDisabled}
      />
      {error && <p className="mt-2 text-xs text-[#f2a7a7]">{error}</p>}
    </div>
  );
}
