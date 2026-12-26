"use client";

import { connectOverlayEvents } from "@/lib/sse";

import { useEffect, useState } from "react";
import {
  OverlayComparisonResult,
  OverlayLocalChangeResponse,
  equipOverlayItem,
  getOverlayEventsUrl,
  getOverlayState,
} from "@/lib/api";
import { errorText } from "@/lib/translate";
import ComparisonCard from "./ComparisonCard";

interface ItemEquipPanelProps {
  /** Exactly the text that was compared: it is what gets equipped. */
  rawText: string;
  comparison: OverlayComparisonResult;
  busy: boolean;
  onComparisonChange: (comparison: OverlayComparisonResult) => void;
  onSelectSlot: (slot: string) => void;
  onClear?: () => void;
  onEquipped: (result: OverlayLocalChangeResponse) => void;
  onAskAI: (comparison: OverlayComparisonResult) => void;
  askAIDisabled: boolean;
}

/** The overlay's comparison card for an item pasted in the main app. */
export default function ItemEquipPanel({
  rawText,
  comparison,
  busy,
  onComparisonChange,
  onSelectSlot,
  onClear,
  onEquipped,
  onAskAI,
  askAIDisabled,
}: ItemEquipPanelProps) {
  const [equipping, setEquipping] = useState(false);
  const [error, setError] = useState("");
  const [timedOut, setTimedOut] = useState(false);

  const character = comparison.deltas.character;
  const pending = !character && Boolean(comparison.character_pending);
  const timeoutS = comparison.character_pending_timeout_s ?? 180;
  const sessionId = comparison.session_id;

  // A non-English item can still be in translation: the server publishes the finished comparison
  useEffect(() => {
    if (!pending) return;
    setTimedOut(false);
    const accept = (raw?: string, next?: OverlayComparisonResult | null) => {
      if (next && raw === rawText && next.session_id === sessionId && !next.character_pending) {
        onComparisonChange(next);
      }
    };
    const es = connectOverlayEvents(getOverlayEventsUrl(), (rawData) => {
      const ev = { data: rawData };
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "connected") {
          // Catch a result that was published before this connection opened
          getOverlayState(sessionId)
            .then((s) => accept(s.latest_comparison_raw, s.latest_comparison))
            .catch(() => {});
        } else if (msg.type === "item_compared") {
          accept(msg.payload?.raw_text, msg.payload?.comparison);
        }
      } catch {
        // keep-alive comment
      }
    });
    const giveUp = window.setTimeout(() => setTimedOut(true), (timeoutS + 10) * 1000);
    return () => {
      es.close();
      window.clearTimeout(giveUp);
    };
  }, [pending, rawText, sessionId, timeoutS, onComparisonChange]);

  const handleEquip = async () => {
    if (!sessionId || !comparison.matched_slot || equipping) return;
    setEquipping(true);
    setError("");
    try {
      const res = await equipOverlayItem(sessionId, rawText, comparison.matched_slot);
      onComparisonChange({
        ...comparison,
        applied: res.local_changes[res.local_changes.length - 1],
      });
      onEquipped(res);
    } catch (err) {
      setError(errorText("err.equip", err));
    } finally {
      setEquipping(false);
    }
  };

  return (
    <ComparisonCard
      comparison={comparison}
      rawText={rawText}
      pendingTimedOut={timedOut}
      isEquipping={equipping || busy}
      equipError={error}
      onSelectSlot={onSelectSlot}
      onClear={onClear}
      onEquip={handleEquip}
      onAskAI={() => onAskAI(comparison)}
      askAIDisabled={askAIDisabled}
    />
  );
}
