"use client";

import { useEffect, useState } from "react";
import { connectOverlayEvents } from "@/lib/sse";
import {
  type OverlayComparisonResult,
  type OverlayLocalChangeResponse,
  type OverlayStateResponse,
  equipOverlayItem,
  getOverlayEventsUrl,
  getOverlayState,
} from "@/lib/api";
import { errorText } from "@/lib/translate";
import ComparisonCard from "./ComparisonCard";
import { isRecord, parseJsonRecord } from "./MobalyticsPanel";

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

async function fetchOverlayStateOrNull(sessionId?: string | null): Promise<OverlayStateResponse | null> {
  try {
    return await getOverlayState(sessionId);
  } catch {
    return null;
  }
}

function isFinishedComparison(
  next: OverlayComparisonResult | null | undefined
): next is OverlayComparisonResult {
  return Boolean(next) && !next?.character_pending;
}

function isOverlayComparisonPayload(
  payload: unknown
): payload is { raw_text?: string; comparison?: OverlayComparisonResult | null } {
  return isRecord(payload);
}

function acceptIfMatchingComparison(opts: {
  raw?: string;
  next?: OverlayComparisonResult | null;
  rawText: string;
  sessionId?: string | null;
  onComparisonChange: (comparison: OverlayComparisonResult) => void;
}): void {
  const { raw, next, rawText, sessionId, onComparisonChange } = opts;
  if (!isFinishedComparison(next)) return;
  if (raw === rawText && next.session_id === sessionId) {
    onComparisonChange(next);
  }
}

function handleOverlayComparisonEvent(
  rawData: string,
  opts: {
    rawText: string;
    sessionId?: string | null;
    onComparisonChange: (comparison: OverlayComparisonResult) => void;
  }
): void {
  const msg = parseJsonRecord(rawData);
  if (!msg) return;
  if (msg.type === "connected") {
    void fetchOverlayStateOrNull(opts.sessionId).then((s) => {
      if (s) {
        acceptIfMatchingComparison({
          raw: s.latest_comparison_raw,
          next: s.latest_comparison,
          ...opts,
        });
      }
    });
  } else if (msg.type === "item_compared" && isOverlayComparisonPayload(msg.payload)) {
    acceptIfMatchingComparison({
      raw: msg.payload.raw_text,
      next: msg.payload.comparison,
      ...opts,
    });
  }
}

function usePendingComparisonSync(params: {
  pending: boolean;
  rawText: string;
  sessionId?: string | null;
  timeoutS: number;
  onComparisonChange: (comparison: OverlayComparisonResult) => void;
}): boolean {
  const { pending, rawText, sessionId, timeoutS, onComparisonChange } = params;
  const [timedOut, setTimedOut] = useState(false);

  useEffect(() => {
    if (!pending) return;
    setTimedOut(false);
    const es = connectOverlayEvents(getOverlayEventsUrl(), (rawData) => {
      handleOverlayComparisonEvent(rawData, { rawText, sessionId, onComparisonChange });
    });
    const giveUp = window.setTimeout(() => setTimedOut(true), (timeoutS + 10) * 1000);
    return () => {
      es.close();
      window.clearTimeout(giveUp);
    };
  }, [pending, rawText, sessionId, timeoutS, onComparisonChange]);

  return timedOut;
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

  const character = comparison.deltas.character;
  const pending = !character && Boolean(comparison.character_pending);
  const timeoutS = comparison.character_pending_timeout_s ?? 180;
  const sessionId = comparison.session_id;
  const timedOut = usePendingComparisonSync({
    pending,
    rawText,
    sessionId,
    timeoutS,
    onComparisonChange,
  });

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
