"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { type PassivePlan, type PassiveRespecOptions, findPassivePlan } from "./api";

export interface PassiveRespecError {
  code: string;
  message: string;
}

/** The passive points helper of the open chat. It lives outside the tree tab, so a running search survives a tab change. */
export function usePassiveRespec(sessionId: string | null) {
  const [options, setOptions] = useState<PassiveRespecOptions>({
    goal: "no_loss",
    mode: "respec",
    points: 5,
    weapon_set: null,
  });
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<PassiveRespecError | null>(null);
  const [plan, setPlan] = useState<PassivePlan | null>(null);
  // Only the latest request may show its result
  const requestRef = useRef(0);

  const show = useCallback((next: PassivePlan | null) => {
    requestRef.current++;
    setRunning(false);
    setError(null);
    setPlan(next);
  }, []);
  const dismiss = useCallback(() => show(null), [show]);

  useEffect(() => dismiss(), [sessionId, dismiss]);

  const run = useCallback(async () => {
    if (!sessionId) {
      setError({ code: "no_build", message: "" });
      return;
    }
    const request = ++requestRef.current;
    setRunning(true);
    setError(null);
    setPlan(null);
    try {
      const result = await findPassivePlan(sessionId, options);
      if (request !== requestRef.current) return;
      if (result.ok) setPlan(result);
      else setError({ code: result.error, message: result.message });
    } catch (e) {
      if (request !== requestRef.current) return;
      setError({ code: "request_failed", message: e instanceof Error ? e.message : "" });
    }
    setRunning(false);
  }, [sessionId, options]);

  return { options, setOptions, running, error, plan, show, dismiss, run };
}

export type PassiveRespecState = ReturnType<typeof usePassiveRespec>;
