"use client";

import { connectOverlayEvents } from "@/lib/sse";
import { type MutableRefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type AttachedBuildElement,
  type ClientLogState,
  type MobalyticsBuild,
  type OverlayBuildSummary,
  type OverlayComparisonResult,
  type OverlayLocalChange,
  type OverlayPreferences,
  type OverlayStateResponse,
  type StreamEvent,
  askAboutComparison,
  clearOverlayComparison,
  compareOverlayItem,
  comparisonElement,
  createSession,
  equipOverlayItem,
  getOverlayEventsUrl,
  getOverlayState,
  stopChatTurn,
  streamChat,
  syncLocalPoB2Build,
  undoOverlayLocalChanges,
  updateOverlayConfig,
} from "@/lib/api";
import { type DrawerHotkey } from "@/lib/hotkey";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { errorText, serverText, translate } from "@/lib/translate";
import { useKeptScroll } from "@/lib/useKeptScroll";
import { isRecord, parseJsonRecord } from "./MobalyticsPanel";
import { useHotkeyCaptureListener } from "./OverlaySettingsPanel";

export type OverlayMode = "mini" | "compare" | "drawer";
export type DrawerTab = "compare" | "chat" | "build";

export interface OverlayChatMsg {
  id: string;
  role: "user" | "assistant";
  content: string;
  isStreaming?: boolean;
  error?: string;
}

interface HotkeyResult {
  ok: boolean;
  reason?: string;
  hotkey: DrawerHotkey;
}

export interface PyWebViewBridge {
  set_mode?: (mode: OverlayMode) => Promise<unknown>;
  set_opacity?: (opacity: number) => Promise<unknown>;
  set_click_through?: (enabled: boolean) => Promise<unknown>;
  set_auto_compare?: (enabled: boolean) => Promise<unknown>;
  set_auto_hide?: (enabled: boolean) => Promise<unknown>;
  compare_clipboard_now?: () => Promise<{ ok: boolean; reason?: string }>;
  open_support_url?: () => Promise<unknown>;
  get_hotkey?: () => Promise<HotkeyResult>;
  set_hotkey?: (vk: number, mods: number, label: string) => Promise<HotkeyResult>;
  reset_hotkey?: () => Promise<HotkeyResult>;

  }
}

const DEFAULT_PREFS: OverlayPreferences = {
  auto_compare_clipboard: true,
  auto_hide_outside_poe2: false,
  opacity: 0.94,
  click_through: false,
};

export function getBridge(): PyWebViewBridge | null {
  if (typeof window === "undefined") return null;
  return window.pywebview?.api ?? null;
}

export function swallowBridge(promise: Promise<unknown> | undefined): void {
  if (promise) void promise.catch(() => null);
}

export function pickDefined<T>(next: T | undefined, fallback: T): T {
  return next === undefined ? fallback : next;
}

function formatNumberMagnitude(val: number): string {
  const abs = Math.abs(val);
  if (abs >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (abs >= 10_000) return `${(val / 1_000).toFixed(1)}k`;
  return Math.round(val).toLocaleString();
}

export function fmtCompact(val: number | null | undefined): string {
  if (typeof val !== "number" || Number.isNaN(val)) return "—";
  return formatNumberMagnitude(val);
}

function isOverlayMode(val: unknown): val is OverlayMode {
  return val === "mini" || val === "compare" || val === "drawer";
}

function hasHotkeyNumbers(rec: Record<string, unknown>): boolean {
  return typeof rec.vk === "number" && typeof rec.mods === "number";
}

function isDrawerHotkey(val: unknown): val is DrawerHotkey {
  if (!isRecord(val)) return false;
  return hasHotkeyNumbers(val) && typeof val.label === "string";
}

async function fetchOverlayStateSafe(sessionId?: string | null): Promise<OverlayStateResponse | null> {
  try {
    return await getOverlayState(sessionId);
  } catch {
    return null;
  }
}

async function clearComparisonSafe(): Promise<boolean> {
  try {
    await clearOverlayComparison();
    return true;
  } catch {
    return false;
  }
}

async function readBrowserClipboardSafe(): Promise<string | null> {
  try {
    return await navigator.clipboard.readText();
  } catch {
    return null;
  }
}

function buildChatContextPayload(build: OverlayBuildSummary | null | undefined): Record<string, unknown> | null {
  if (!build) return null;
  const buildPayload: MobalyticsBuild = {
    url: build.url,
    title: build.title,
    author: "",
    tags: [],
    guide_notes: build.guide_notes ?? "",
    pob_stats: build.pob_stats,
    pob_config: build.pob_config,
    variants: [
      {
        id: "active",
        title: build.title,
        items: build.items,
        swap_items: build.swap_items,
        skills: build.skills,
        passives: {
          total_selected: build.keystones.length + build.notables.length,
          selected_ids: [],
          keystones: build.keystones,
          notables: build.notables,
        },
      },
    ],
  };
  return { ...buildPayload };
}

function useStatusNotice() {
  const [statusNotice, setStatusNotice] = useState("");
  const flashNotice = useCallback((msg: string) => {
    setStatusNotice(msg);
    window.setTimeout(() => {
      setStatusNotice((prev) => (prev === msg ? "" : prev));
    }, 3200);
  }, []);
  return { statusNotice, flashNotice };
}

function readNativeBridgeHotkey(onLabel: (label: string) => void): void {
  const getter = getBridge()?.get_hotkey;
  if (!getter) return;
  void getter()
    .then((res) => {
      if (res?.hotkey?.label) onLabel(res.hotkey.label);
    })
    .catch(() => null);
}

function useInitialNativeHotkey(isNative: boolean, onLabel: (label: string) => void): void {
  useEffect(() => {
    if (!isNative) return;
    const load = () => readNativeBridgeHotkey(onLabel);
    load();
    window.addEventListener("pywebviewready", load);
    return () => window.removeEventListener("pywebviewready", load);
  }, [isNative, onLabel]);
}

function submitCapturedHotkeyToBridge(
  hotkey: DrawerHotkey,
  applyHotkeyResult: (res: HotkeyResult | undefined) => void,
  stopKeyCapture: () => void
): void {
  const setHotkey = getBridge()?.set_hotkey;
  if (!setHotkey) {
    stopKeyCapture();
    return;
  }
  void setHotkey(hotkey.vk, hotkey.mods, hotkey.label)
    .then((res) => {
      applyHotkeyResult(res);
      if (!res?.ok) swallowBridge(getBridge()?.pause_hotkey?.(false));
    })
    .catch(() => stopKeyCapture());
}

function formatHotkeyResultMessage(res: HotkeyResult): string {
  if (res.ok) return translate("overlay.key_set", { key: res.hotkey.label });
  return errorText("err.key", res.reason);
}

function useNativeHotkeyBridge(isNative: boolean, flashNotice: (msg: string) => void) {
  const [drawerKey, setDrawerKey] = useState('"');
  const [isCapturingKey, setIsCapturingKey] = useState(false);
  useInitialNativeHotkey(isNative, setDrawerKey);

  const startKeyCapture = useCallback(() => {
    setIsCapturingKey(true);
    swallowBridge(getBridge()?.pause_hotkey?.(true));
  }, []);

  const stopKeyCapture = useCallback(() => {
    setIsCapturingKey(false);
    swallowBridge(getBridge()?.pause_hotkey?.(false));
  }, []);

  const applyHotkeyResult = useCallback(
    (res: HotkeyResult | undefined) => {
      if (!res) return;
      if (res.hotkey?.label) setDrawerKey(res.hotkey.label);
      flashNotice(formatHotkeyResultMessage(res));
    },
    [flashNotice]
  );

  const resetDrawerKey = useCallback(() => {
    const resetter = getBridge()?.reset_hotkey;
    if (resetter) void resetter().then(applyHotkeyResult).catch(() => null);
  }, [applyHotkeyResult]);

  const onCapturedHotkey = useCallback(
    (hotkey: DrawerHotkey) => {
      setIsCapturingKey(false);
      submitCapturedHotkeyToBridge(hotkey, applyHotkeyResult, stopKeyCapture);
    },
    [applyHotkeyResult, stopKeyCapture]
  );

  useHotkeyCaptureListener(isCapturingKey, stopKeyCapture, onCapturedHotkey);
  return { drawerKey, isCapturingKey, startKeyCapture, stopKeyCapture, applyHotkeyResult, resetDrawerKey };
}

function syncBridgeFlags(bridge: PyWebViewBridge, current: OverlayPreferences, next: OverlayPreferences): void {
  if (next.auto_hide_outside_poe2 !== current.auto_hide_outside_poe2) {
    swallowBridge(bridge.set_auto_hide?.(next.auto_hide_outside_poe2));
  }
  if (next.auto_compare_clipboard !== current.auto_compare_clipboard) {
    swallowBridge(bridge.set_auto_compare?.(next.auto_compare_clipboard));
  }
}

function syncBridgeOpacity(
  bridge: PyWebViewBridge,
  currentOpacity: number,
  nextOpacity: number,
  dragging: boolean
): void {
  if (nextOpacity !== currentOpacity && !dragging) {
    swallowBridge(bridge.set_opacity?.(nextOpacity));
  }
}

function syncBridgeClickThrough(
  bridge: PyWebViewBridge,
  currentLocked: boolean,
  nextLocked: boolean,
  onCollapseMini: () => void
): void {
  if (nextLocked !== currentLocked) {
    swallowBridge(bridge.set_click_through?.(nextLocked));
    if (nextLocked) onCollapseMini();
  }
}

function useWindowPrefsApplier(
  prefs: OverlayPreferences,
  isDraggingOpacityRef: MutableRefObject<boolean>,
  setModeState: (mode: OverlayMode) => void
) {
  const prefsRef = useRef(prefs);
  useEffect(() => {
    prefsRef.current = prefs;
  }, [prefs]);

  return useCallback(
    (next: OverlayPreferences) => {
      const bridge = getBridge();
      if (!bridge) return;
      const current = prefsRef.current;
      syncBridgeFlags(bridge, current, next);
      syncBridgeOpacity(bridge, current.opacity, next.opacity, isDraggingOpacityRef.current);
      syncBridgeClickThrough(bridge, current.click_through, next.click_through, () => setModeState("mini"));
    },
    [isDraggingOpacityRef, setModeState]
  );
}

function mergePreferencePatch(prev: OverlayPreferences, patch: Partial<OverlayPreferences>): OverlayPreferences {
  return {
    auto_compare_clipboard: pickDefined(patch.auto_compare_clipboard, prev.auto_compare_clipboard),
    auto_hide_outside_poe2: pickDefined(patch.auto_hide_outside_poe2, prev.auto_hide_outside_poe2),
    opacity: pickDefined(patch.opacity, prev.opacity),
    click_through: pickDefined(patch.click_through, prev.click_through),
  };
}

function forwardPatchToBridge(patch: Partial<OverlayPreferences>): void {
  const bridge = getBridge();
  if (!bridge) return;
  if (patch.opacity !== undefined) swallowBridge(bridge.set_opacity?.(patch.opacity));
  if (patch.click_through !== undefined) swallowBridge(bridge.set_click_through?.(patch.click_through));
}

function forwardBehaviorPatchToBridge(patch: Partial<OverlayPreferences>): void {
  const bridge = getBridge();
  if (!bridge) return;
  if (patch.auto_compare_clipboard !== undefined) {
    swallowBridge(bridge.set_auto_compare?.(patch.auto_compare_clipboard));
  }
  if (patch.auto_hide_outside_poe2 !== undefined) {
    swallowBridge(bridge.set_auto_hide?.(patch.auto_hide_outside_poe2));
  }
}

interface CommandHandlers {
  setModeState: (mode: OverlayMode) => void;
  setDrawerTab: (tab: DrawerTab) => void;
  setPrefs: React.Dispatch<React.SetStateAction<OverlayPreferences>>;
  applyHotkeyResult: (res: HotkeyResult | undefined) => void;
  resetDrawerKey: () => void;
}

const NAV_TAB_BY_COMMAND: Record<string, DrawerTab> = {
  open_compare: "compare",
  open_chat: "chat",
};

function handleDrawerTabOrCollapseCommand(cmd: string, h: CommandHandlers): boolean {
  const tab = NAV_TAB_BY_COMMAND[cmd];
  if (tab) {
    h.setDrawerTab(tab);
    h.setModeState("drawer");
    return true;
  }
  if (cmd === "collapse") {
    h.setModeState("mini");
    return true;
  }
  return false;
}

function handleNavigationCommand(cmd: string, payload: Record<string, unknown> | undefined, h: CommandHandlers): boolean {
  if (cmd === "toggle_drawer") {
    h.setModeState(isOverlayMode(payload?.mode) ? payload.mode : "drawer");
    return true;
  }
  return handleDrawerTabOrCollapseCommand(cmd, h);
}

function applyRemoteHotkeySet(payload: Record<string, unknown> | undefined, h: CommandHandlers): void {
  if (!isDrawerHotkey(payload)) return;
  const setHotkey = getBridge()?.set_hotkey;
  if (setHotkey) void setHotkey(payload.vk, payload.mods, payload.label).then(h.applyHotkeyResult).catch(() => null);
}

function handleHotkeyCommand(cmd: string, payload: Record<string, unknown> | undefined, h: CommandHandlers): boolean {
  if (cmd === "set_drawer_key") {
    applyRemoteHotkeySet(payload, h);
    return true;
  }
  if (cmd === "reset_drawer_key") {
    h.resetDrawerKey();
    return true;
  }
  return false;
}

function applyToggleClickThrough(payload: Record<string, unknown> | undefined, h: CommandHandlers): void {
  const locked = Boolean(payload?.click_through);
  h.setPrefs((p) => ({ ...p, click_through: locked }));
  if (locked) h.setModeState("mini");
}

function handleSystemCommand(cmd: string, payload: Record<string, unknown> | undefined, h: CommandHandlers): void {
  if (handleHotkeyCommand(cmd, payload, h)) return;
  if (cmd === "toggle_click_through") applyToggleClickThrough(payload, h);
  else if (cmd === "quit") swallowBridge(getBridge()?.close_overlay?.());
}

function resolvePendingTimeoutSeconds(comparison: OverlayComparisonResult | null): number {
  if (!comparison?.character_pending) return 0;
  return comparison.character_pending_timeout_s ?? 195;
}

function usePendingTimeoutTracker(
  comparison: OverlayComparisonResult | null,
  comparisonRaw: string,
  compareSeq: number,
  resyncComparison: () => Promise<void>
): boolean {
  const [pendingTimedOut, setPendingTimedOut] = useState(false);
  const pendingTimeoutS = resolvePendingTimeoutSeconds(comparison);

  useEffect(() => {
    setPendingTimedOut(false);
    if (!pendingTimeoutS) return;
    const poll = window.setInterval(() => void resyncComparison(), 15000);
    const giveUp = window.setTimeout(() => {
      void resyncComparison().finally(() => setPendingTimedOut(true));
    }, (pendingTimeoutS + 10) * 1000);
    return () => {
      window.clearInterval(poll);
      window.clearTimeout(giveUp);
    };
  }, [comparisonRaw, compareSeq, pendingTimeoutS, resyncComparison]);

  return pendingTimedOut;
}

function shouldCollapseToMiniOnKey(
  key: string,
  ctx: { isNative: boolean; mode: OverlayMode; isCapturingKey: boolean }
): boolean {
  if (key !== "Escape" || !ctx.isNative) return false;
  return ctx.mode !== "mini" && !ctx.isCapturingKey;
}

function useEscapeToMini(
  isNative: boolean,
  mode: OverlayMode,
  isCapturingKey: boolean,
  setMode: (next: OverlayMode) => void
): void {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (shouldCollapseToMiniOnKey(e.key, { isNative, mode, isCapturingKey })) setMode("mini");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isNative, mode, isCapturingKey, setMode]);
}

function applyStreamEventToMessage(msg: OverlayChatMsg, ev: StreamEvent): OverlayChatMsg {
  if (ev.type === "token") return { ...msg, content: msg.content + ev.text };
  if (ev.type === "error") return { ...msg, error: errorText("err.chat", ev.message), isStreaming: false };
  if (ev.type === "done") return { ...msg, isStreaming: false };
  return msg;
}

function updateMessageById(
  messages: OverlayChatMsg[],
  targetId: string,
  updater: (msg: OverlayChatMsg) => OverlayChatMsg
): OverlayChatMsg[] {
  return messages.map((m) => (m.id === targetId ? updater(m) : m));
}

function recordStreamException(
  err: unknown,
  assistantId: string,
  setMessages: React.Dispatch<React.SetStateAction<OverlayChatMsg[]>>
): void {
  if (err instanceof Error && err.name === "AbortError") return;
  setMessages((prev) =>
    updateMessageById(prev, assistantId, (m) => ({ ...m, error: errorText("err.chat", err), isStreaming: false }))
  );
}

async function executeOverlayChatStream(opts: {
  assistantId: string;
  nextHistory: { role: "user" | "assistant"; content: string }[];
  attached: AttachedBuildElement[] | undefined;
  sessionId: string | undefined;
  loadedBuildForChat: Record<string, unknown> | null;
  abortRef: MutableRefObject<AbortController | null>;
  turnIdRef: MutableRefObject<string | null>;
  setMessages: React.Dispatch<React.SetStateAction<OverlayChatMsg[]>>;
  setIsStreaming: (v: boolean) => void;
}): Promise<void> {
  const controller = new AbortController();
  opts.abortRef.current = controller;
  const turnId = crypto.randomUUID();
  opts.turnIdRef.current = turnId;
  try {
    await streamChat(
      opts.nextHistory,
      "auto",
      "wiki_only",
      (ev) => opts.setMessages((prev) => updateMessageById(prev, opts.assistantId, (m) => applyStreamEventToMessage(m, ev))),
      controller.signal,
      opts.sessionId,
      opts.attached,
      opts.loadedBuildForChat,
      undefined,
      turnId
    );
  } catch (err) {
    recordStreamException(err, opts.assistantId, opts.setMessages);
  } finally {
    opts.setIsStreaming(false);
    opts.abortRef.current = null;
  }
}

function collectAttachedComparison(
  includeCompared: boolean,
  comparison: OverlayComparisonResult | null
): AttachedBuildElement[] | undefined {
  if (!includeCompared || !comparison) return undefined;
  return [comparisonElement(comparison)];
}

function nonEmptyOrUndefined(val: string | null | undefined): string | undefined {
  return val ? val : undefined;
}

function useOverlayChatController(opts: {
  selectedSessionId: string;
  comparison: OverlayComparisonResult | null;
  loadedBuildForChat: Record<string, unknown> | null;
}) {
  const [messages, setMessages] = useState<OverlayChatMsg[]>([]);
  const [chatInput, setChatInput] = useState("");
  const [isStreaming, setIsStreaming] = useState(false);
  const [attachCompared, setAttachCompared] = useState(true);
  const abortRef = useRef<AbortController | null>(null);
  const turnIdRef = useRef<string | null>(null);
  const { attach: chatScrollRef, follow: followChat } = useKeptScroll(messages);
  const snapRef = useRef({ messages, attachCompared, isStreaming, ...opts });
  snapRef.current = { messages, attachCompared, isStreaming, ...opts };

  const sendOverlayPrompt = useCallback(
    async (promptText: string, includeCompared?: boolean) => {
      const snap = snapRef.current;
      const trimmed = promptText.trim();
      if (!trimmed || snap.isStreaming) return;
      const assistantId = `a-${Date.now() + 1}`;
      const nextHistory = [...snap.messages.map((m) => ({ role: m.role, content: m.content })), { role: "user" as const, content: trimmed }];
      const attached = collectAttachedComparison(pickDefined(includeCompared, snap.attachCompared), snap.comparison);
      followChat();
      setMessages((prev) => [...prev, { id: `u-${Date.now()}`, role: "user", content: trimmed }, { id: assistantId, role: "assistant", content: "", isStreaming: true }]);
      setChatInput("");
      setIsStreaming(true);
      await executeOverlayChatStream({ assistantId, nextHistory, attached, sessionId: nonEmptyOrUndefined(snap.selectedSessionId), loadedBuildForChat: snap.loadedBuildForChat, abortRef, turnIdRef, setMessages, setIsStreaming });
    },
    [followChat]
  );

  const stopStream = useCallback(() => {
    if (turnIdRef.current) void stopChatTurn(turnIdRef.current);
    abortRef.current?.abort();
  }, []);

  return { messages, setMessages, chatInput, setChatInput, isStreaming, attachCompared, setAttachCompared, chatScrollRef, sendOverlayPrompt, stopStream };
}


function detectNativeOverlayFlag(): boolean {
  if (typeof window === "undefined") return false;
  const params = new URLSearchParams(window.location.search);
  return params.get("native") === "1" || Boolean(window.pywebview?.api);
}

function isOverlayPreferencePayload(val: unknown): val is OverlayPreferences {
  return isRecord(val) && typeof val.opacity === "number";
}

function isClientLogPayload(val: unknown): val is ClientLogState {
  return isRecord(val) && typeof val.found === "boolean";
}

interface ItemComparedPayload {
  comparison: OverlayComparisonResult;
  raw_text?: string;
  update?: boolean;
}

function isItemComparedPayload(val: unknown): val is ItemComparedPayload {
  return isRecord(val) && isRecord(val.comparison);
}

interface SseDispatchDeps {
  resyncComparison: () => Promise<void>;
  setClientLog: (log: ClientLogState) => void;
  applyPrefsToWindow: (prefs: OverlayPreferences) => void;
  isDraggingOpacityRef: MutableRefObject<boolean>;
  setPrefs: React.Dispatch<React.SetStateAction<OverlayPreferences>>;
  clearLocalComparison: () => void;
  reloadSelectedSession: () => void;
  applyBackgroundComparisonUpdate: (raw: string, cmp: OverlayComparisonResult) => void;
  applyFreshComparison: (raw: string, cmp: OverlayComparisonResult) => void;
  applyOverlayCommand: (cmd: string, payload?: Record<string, unknown>) => void;
}

function handleConnectedOrBuildEvent(type: unknown, deps: SseDispatchDeps): boolean {
  if (type === "connected") {
    void deps.resyncComparison();
    return true;
  }
  if (type === "build_updated") {
    deps.reloadSelectedSession();
    return true;
  }
  return false;
}

function handleClientLogOrClearEvent(type: unknown, payload: unknown, deps: SseDispatchDeps): boolean {
  if (type === "client_log" && isClientLogPayload(payload)) {
    deps.setClientLog(payload);
    return true;
  }
  if (type === "comparison_cleared") {
    deps.clearLocalComparison();
    return true;
  }
  return false;
}

function handlePrefsEvent(type: unknown, payload: unknown, deps: SseDispatchDeps): boolean {
  if (type !== "preferences" || !isOverlayPreferencePayload(payload)) return false;
  deps.applyPrefsToWindow(payload);
  deps.setPrefs((prev) => (deps.isDraggingOpacityRef.current ? { ...payload, opacity: prev.opacity } : payload));
  return true;
}

function dispatchRemoteCommandPayload(payload: unknown, deps: SseDispatchDeps): void {
  if (!isRecord(payload) || typeof payload.command !== "string") return;
  deps.applyOverlayCommand(payload.command, isRecord(payload.payload) ? payload.payload : undefined);
}

function handleItemComparedEvent(payload: unknown, deps: SseDispatchDeps): void {
  if (!isItemComparedPayload(payload)) return;
  const raw = payload.raw_text ?? "";
  if (payload.update) deps.applyBackgroundComparisonUpdate(raw, payload.comparison);
  else deps.applyFreshComparison(raw, payload.comparison);
}

function dispatchCommandOrCompareEvent(msg: Record<string, unknown>, deps: SseDispatchDeps): void {
  if (msg.type === "overlay_command") dispatchRemoteCommandPayload(msg.payload, deps);
  else if (msg.type === "item_compared") handleItemComparedEvent(msg.payload, deps);
}

function dispatchSseFrame(msg: Record<string, unknown>, deps: SseDispatchDeps): void {
  if (handleConnectedOrBuildEvent(msg.type, deps)) return;
  if (handleClientLogOrClearEvent(msg.type, msg.payload, deps)) return;
  if (!handlePrefsEvent(msg.type, msg.payload, deps)) dispatchCommandOrCompareEvent(msg, deps);
}

function useOverlayEventSubscription(deps: SseDispatchDeps): void {
  const depsRef = useRef(deps);
  depsRef.current = deps;

  useEffect(() => {
    const es = connectOverlayEvents(getOverlayEventsUrl(), (rawData) => {
      const msg = parseJsonRecord(rawData);
      if (msg) dispatchSseFrame(msg, depsRef.current);
    });
    return () => es.close();
  }, []);
}

function isMissingSessionError(err: unknown): boolean {
  return err instanceof Error && /session does not exist/i.test(err.message);
}

async function executeManualCompareRequest(opts: {
  cleaned: string;
  sessionId: string | null;
  slotOverride: string | null;
  onSuccess: (cmp: OverlayComparisonResult) => void;
  onError: (err: unknown) => void;
  onFinally: () => void;
}): Promise<void> {
  try {
    const res = await compareOverlayItem(opts.cleaned, {
      sessionId: opts.sessionId,
      slotOverride: opts.slotOverride,
      source: "manual",
    });
    opts.onSuccess(res.comparison);
  } catch (err) {
    opts.onError(err);
  } finally {
    opts.onFinally();
  }
}

async function executeNativeBridgeClipboardCompare(
  compareNow: () => Promise<{ ok: boolean; reason?: string }>,
  onInvalidClipboard: (reason: string) => void
): Promise<void> {
  const res = await compareNow();
  if (!res?.ok) {
    onInvalidClipboard(serverText(pickDefined(res?.reason, "Clipboard does not contain a PoE 2 Ctrl+C item.")));
  }
}

async function executeBrowserClipboardCompare(
  onCompareText: (text: string) => Promise<void>,
  onBlocked: () => void
): Promise<void> {
  if (!navigator.clipboard?.readText) return;
  const text = await readBrowserClipboardSafe();
  if (text !== null) await onCompareText(text);
  else onBlocked();
}

function useComparisonStateData() {
  const [comparison, setComparison] = useState<OverlayComparisonResult | null>(null);
  const [comparisonRaw, setComparisonRaw] = useState("");
  const [manualPaste, setManualPaste] = useState("");
  const [compareError, setCompareError] = useState("");
  const [isComparing, setIsComparing] = useState(false);
  const [compareSeq, setCompareSeq] = useState(0);
  const [isEquipping, setIsEquipping] = useState(false);
  const [equipError, setEquipError] = useState("");

  const clearLocalComparison = useCallback(() => {
    setComparison(null);
    setComparisonRaw("");
    setManualPaste("");
    setCompareError("");
    setEquipError("");
  }, []);

  return {
    comparison, setComparison, comparisonRaw, setComparisonRaw, manualPaste, setManualPaste,
    compareError, setCompareError, isComparing, setIsComparing, compareSeq, setCompareSeq,
    isEquipping, setIsEquipping, equipError, setEquipError, clearLocalComparison,
  };
}

async function runResyncComparisonIfMatching(
  setComparisonRaw: React.Dispatch<React.SetStateAction<string>>,
  setComparison: (cmp: OverlayComparisonResult) => void
): Promise<void> {
  const data = await fetchOverlayStateSafe();
  if (!data?.latest_comparison) return;
  const latest = data.latest_comparison;
  const raw = pickDefined(data.latest_comparison_raw, "");
  setComparisonRaw((prevRaw) => {
    if (prevRaw && prevRaw === raw) setComparison(latest);
    return prevRaw;
  });
}

function nonEmptyOrNull(val: string | null | undefined): string | null {
  return val ? val : null;
}

function useManualAndClipboardCompare(
  data: ReturnType<typeof useComparisonStateData>,
  opts: {
    selectedSessionIdRef: MutableRefObject<string>;
    loadState: (sid?: string | null) => Promise<void>;
    setAttachCompared: (v: boolean) => void;
    setDrawerTab: (tab: DrawerTab) => void;
    setMode: (mode: OverlayMode) => void;
  }
) {
  const { setComparison, setComparisonRaw, setCompareSeq, setCompareError, setEquipError, setManualPaste, setIsComparing } = data;
  const { selectedSessionIdRef, loadState, setAttachCompared, setDrawerTab, setMode } = opts;

  const handleManualCompare = useCallback(
    async (raw: string, slotOverride?: string | null) => {
      const cleaned = raw.trim();
      if (!cleaned) return;
      setIsComparing(true);
      setCompareError("");
      setEquipError("");
      await executeManualCompareRequest({
        cleaned,
        sessionId: nonEmptyOrNull(selectedSessionIdRef.current),
        slotOverride: nonEmptyOrNull(slotOverride),
        onSuccess: (cmp) => { setComparison(cmp); setComparisonRaw(cleaned); setCompareSeq((n) => n + 1); setManualPaste(""); setAttachCompared(true); },
        onError: (err) => { setCompareError(errorText("err.parse", err)); if (isMissingSessionError(err)) void loadState(null); },
        onFinally: () => setIsComparing(false),
      });
    },
    [loadState, selectedSessionIdRef, setAttachCompared, setCompareError, setCompareSeq, setComparison, setComparisonRaw, setEquipError, setIsComparing, setManualPaste]
  );

  const handleClipboardButton = useCallback(async () => {
    const compareNow = getBridge()?.compare_clipboard_now;
    if (compareNow) {
      await executeNativeBridgeClipboardCompare(compareNow, (msg) => { setCompareError(msg); setDrawerTab("compare"); setMode("drawer"); });
      return;
    }
    await executeBrowserClipboardCompare(handleManualCompare, () => setCompareError(translate("overlay.clip_blocked")));
  }, [handleManualCompare, setCompareError, setDrawerTab, setMode]);

  return { handleManualCompare, handleClipboardButton };
}

function useOverlayComparisonController(opts: {
  selectedSessionIdRef: MutableRefObject<string>;
  loadState: (sid?: string | null) => Promise<void>;
  setAttachCompared: (v: boolean) => void;
  setDrawerTab: (tab: DrawerTab) => void;
  setMode: (mode: OverlayMode) => void;
  setModeState: React.Dispatch<React.SetStateAction<OverlayMode>>;
}) {
  const { setAttachCompared, setDrawerTab, setModeState } = opts;
  const data = useComparisonStateData();
  const { setComparison, setComparisonRaw, setCompareSeq, setCompareError, setEquipError, clearLocalComparison } = data;
  const manual = useManualAndClipboardCompare(data, opts);

  const applyFreshComparison = useCallback(
    (raw: string, cmp: OverlayComparisonResult) => {
      setComparison(cmp);
      setComparisonRaw(raw);
      setCompareSeq((n) => n + 1);
      setCompareError("");
      setEquipError("");
      setAttachCompared(true);
      setDrawerTab("compare");
      setModeState((prev) => (prev === "drawer" ? "drawer" : "compare"));
    },
    [setAttachCompared, setCompareError, setCompareSeq, setComparison, setComparisonRaw, setDrawerTab, setEquipError, setModeState]
  );

  const applyBackgroundComparisonUpdate = useCallback(
    (raw: string, cmp: OverlayComparisonResult) => {
      setComparisonRaw((prevRaw) => { if (prevRaw === raw) setComparison(cmp); return prevRaw; });
    },
    [setComparison, setComparisonRaw]
  );

  const resyncComparison = useCallback(() => runResyncComparisonIfMatching(setComparisonRaw, setComparison), [setComparison, setComparisonRaw]);
  const handleClearComparison = useCallback(async () => { clearLocalComparison(); await clearComparisonSafe(); }, [clearLocalComparison]);

  return { ...data, ...manual, applyFreshComparison, applyBackgroundComparisonUpdate, resyncComparison, handleClearComparison };
}

function hasMatchedSessionSlot(
  cmp: OverlayComparisonResult | null
): cmp is OverlayComparisonResult & { matched_slot: string; session_id: string } {
  if (!cmp) return false;
  return Boolean(cmp.matched_slot && cmp.session_id);
}

function canEquipReadyPayload(
  cmp: OverlayComparisonResult | null,
  raw: string,
  busy: boolean
): cmp is OverlayComparisonResult & { matched_slot: string; session_id: string } {
  if (busy || !raw) return false;
  return hasMatchedSessionSlot(cmp);
}

function formatSyncPoBNotice(replacedCount: number | undefined): string {
  if (replacedCount) return translate("overlay.synced_replaced", { n: replacedCount });
  return translate("overlay.synced");
}

async function executePoBSync(
  selectedSessionId: string,
  loadState: (sid?: string | null) => Promise<void>,
  flashNotice: (msg: string) => void,
  setBusy: (v: boolean) => void
): Promise<void> {
  setBusy(true);
  try {
    const res = await syncLocalPoB2Build(selectedSessionId ? selectedSessionId : undefined);
    await loadState(pickDefined(res.session?.id, selectedSessionId));
    flashNotice(formatSyncPoBNotice(res.replaced_local_changes));
  } catch (err) {
    flashNotice(errorText("err.refresh", err));
  } finally {
    setBusy(false);
  }
}

async function executeEquipCandidate(opts: {
  sessionId: string;
  slot: string;
  raw: string;
  reloadSessionId: string;
  setBusy: (v: boolean) => void;
  setError: (msg: string) => void;
  setComparison: (cmp: OverlayComparisonResult) => void;
  loadState: (sid?: string | null) => Promise<void>;
}): Promise<void> {
  opts.setBusy(true);
  opts.setError("");
  try {
    const res = await equipOverlayItem(opts.sessionId, opts.raw, opts.slot);
    if (res.comparison) opts.setComparison(res.comparison);
    await opts.loadState(opts.reloadSessionId);
  } catch (err) {
    opts.setError(errorText("err.equip", err));
  } finally {
    opts.setBusy(false);
  }
}

async function executeUndoLocalChanges(opts: {
  sessionId: string;
  setBusy: (v: boolean) => void;
  setError: (msg: string) => void;
  onSuccess: (msg: string) => Promise<void>;
}): Promise<void> {
  opts.setBusy(true);
  opts.setError("");
  try {
    const res = await undoOverlayLocalChanges(opts.sessionId);
    await opts.onSuccess(serverText(res.message));
  } catch (err) {
    opts.setError(errorText("err.undo", err));
  } finally {
    opts.setBusy(false);
  }
}

async function tryEquipFromController(
  cmpCtrl: ReturnType<typeof useOverlayComparisonController>,
  selectedSessionIdRef: MutableRefObject<string>,
  loadState: (sid?: string | null) => Promise<void>
): Promise<void> {
  const { comparison, comparisonRaw, isEquipping, setIsEquipping, setEquipError, setComparison } = cmpCtrl;
  if (!canEquipReadyPayload(comparison, comparisonRaw, isEquipping)) return;
  const reloadId = selectedSessionIdRef.current ? selectedSessionIdRef.current : comparison.session_id;
  await executeEquipCandidate({
    sessionId: comparison.session_id,
    slot: comparison.matched_slot,
    raw: comparisonRaw,
    reloadSessionId: reloadId,
    setBusy: setIsEquipping,
    setError: setEquipError,
    setComparison,
    loadState,
  });
}

function useBuildAndEquipActions(opts: {
  state: OverlayStateResponse | null;
  selectedSessionId: string;
  selectedSessionIdRef: MutableRefObject<string>;
  localChangesCount: number;
  cmpCtrl: ReturnType<typeof useOverlayComparisonController>;
  loadState: (sid?: string | null) => Promise<void>;
  flashNotice: (msg: string) => void;
}) {
  const { state, selectedSessionId, selectedSessionIdRef, localChangesCount, cmpCtrl, loadState, flashNotice } = opts;
  const [isRefreshingPoB, setIsRefreshingPoB] = useState(false);
  const [confirmRefreshPoB, setConfirmRefreshPoB] = useState(false);
  const [isUndoingLocal, setIsUndoingLocal] = useState(false);
  const [localChangesError, setLocalChangesError] = useState("");
  const [showLocalChanges, setShowLocalChanges] = useState(false);

  const runRefreshPoB = useCallback(async () => {
    setConfirmRefreshPoB(false);
    await executePoBSync(selectedSessionId, loadState, flashNotice, setIsRefreshingPoB);
  }, [flashNotice, loadState, selectedSessionId]);

  const handleRefreshPoB = useCallback(() => {
    if (localChangesCount > 0) setConfirmRefreshPoB(true);
    else void runRefreshPoB();
  }, [localChangesCount, runRefreshPoB]);

  const handleEquipped = useCallback(
    () => tryEquipFromController(cmpCtrl, selectedSessionIdRef, loadState),
    [cmpCtrl, loadState, selectedSessionIdRef]
  );

  const handleUndoLocalChanges = useCallback(async () => {
    const sessionId = state?.active_session?.id;
    if (!sessionId || isUndoingLocal) return;
    await executeUndoLocalChanges({
      sessionId,
      setBusy: setIsUndoingLocal,
      setError: setLocalChangesError,
      onSuccess: async (notice) => { await loadState(sessionId); setShowLocalChanges(false); flashNotice(notice); },
    });
  }, [flashNotice, isUndoingLocal, loadState, state?.active_session?.id]);

  return { isRefreshingPoB, confirmRefreshPoB, setConfirmRefreshPoB, isUndoingLocal, localChangesError, showLocalChanges, setShowLocalChanges, runRefreshPoB, handleRefreshPoB, handleEquipped, handleUndoLocalChanges };
}

function createOverlayChatSessionSpec(current: OverlayStateResponse["active_session"] | undefined) {
  const envKey = current?.env_key ? current.env_key : "general";
  const envTitle = current?.env_title ? current.env_title : "General";
  const title = envKey === "general" ? "New Build Session" : `${current?.env_title} — New Chat`;
  return { title, envKey, envTitle };
}

async function executeStartNewOverlayChat(opts: {
  currentSession: OverlayStateResponse["active_session"] | undefined;
  setBusy: (v: boolean) => void;
  onCreated: (createdId: string) => Promise<void>;
  flashNotice: (msg: string) => void;
}): Promise<void> {
  opts.setBusy(true);
  try {
    const spec = createOverlayChatSessionSpec(opts.currentSession);
    const created = await createSession(spec.title, undefined, spec.envKey, spec.envTitle);
    await opts.onCreated(created.id);
    opts.flashNotice(translate("overlay.new_chat_started"));
  } catch (err) {
    opts.flashNotice(errorText("err.new_chat", err));
  } finally {
    opts.setBusy(false);
  }
}

function isFreshUnusedSession(msgCount: number, freshId: string, selectedId: string): boolean {
  if (msgCount > 0 || !freshId) return false;
  return freshId === selectedId;
}

function useNewOverlayChatAction(opts: {
  state: OverlayStateResponse | null;
  selectedSessionId: string;
  chat: ReturnType<typeof useOverlayChatController>;
  onSessionChange: (newId: string) => Promise<void>;
  flashNotice: (msg: string) => void;
}) {
  const { state, selectedSessionId, chat, onSessionChange, flashNotice } = opts;
  const [isStartingChat, setIsStartingChat] = useState(false);
  const freshSessionIdRef = useRef("");
  const latestRef = useRef({ state, selectedSessionId, chat, isStartingChat, onSessionChange, flashNotice });
  latestRef.current = { state, selectedSessionId, chat, isStartingChat, onSessionChange, flashNotice };

  const handleNewChat = useCallback(async () => {
    const cur = latestRef.current;
    if (cur.chat.isStreaming || cur.isStartingChat) return;
    if (isFreshUnusedSession(cur.chat.messages.length, freshSessionIdRef.current, cur.selectedSessionId)) {
      cur.flashNotice(translate("overlay.new_chat_already"));
      return;
    }
    await executeStartNewOverlayChat({
      currentSession: cur.state?.active_session,
      setBusy: setIsStartingChat,
      onCreated: async (createdId) => {
        freshSessionIdRef.current = createdId;
        cur.chat.setMessages([]);
        cur.chat.setChatInput("");
        await cur.onSessionChange(createdId);
      },
      flashNotice: cur.flashNotice,
    });
  }, []);

  return { isStartingChat, handleNewChat };
}

function formatLogStatusKey(found: boolean): "overlay.log_connected" | "overlay.log_missing" {
  return found ? "overlay.log_connected" : "overlay.log_missing";
}

async function persistOverlayConfigPatch(
  patch: Partial<OverlayPreferences> & { client_txt_path?: string },
  setPrefs: React.Dispatch<React.SetStateAction<OverlayPreferences>>,
  setClientLog: React.Dispatch<React.SetStateAction<ClientLogState | null>>,
  flashNotice: (msg: string) => void
): Promise<void> {
  const hasPathPatch = patch.client_txt_path !== undefined;
  try {
    const res = await updateOverlayConfig(patch);
    setPrefs(res.preferences);
    setClientLog(res.client_log);
    if (hasPathPatch) flashNotice(translate(formatLogStatusKey(res.client_log.found)));
  } catch (err) {
    flashNotice(errorText("err.save", hasPathPatch ? err : undefined));
  }
}

function useOverlayPreferenceUpdater(opts: {
  setPrefs: React.Dispatch<React.SetStateAction<OverlayPreferences>>;
  setClientLog: React.Dispatch<React.SetStateAction<ClientLogState | null>>;
  isDraggingOpacityRef: MutableRefObject<boolean>;
  flashNotice: (msg: string) => void;
}) {
  const { setPrefs, setClientLog, isDraggingOpacityRef, flashNotice } = opts;
  const opacitySaveTimerRef = useRef<number | null>(null);

  const handleOpacityChange = useCallback(
    (nextOpacity: number) => {
      const clamped = Math.max(0.35, Math.min(1, nextOpacity));
      isDraggingOpacityRef.current = true;
      setPrefs((prev) => ({ ...prev, opacity: clamped }));
      swallowBridge(getBridge()?.set_opacity?.(clamped));
      if (opacitySaveTimerRef.current) window.clearTimeout(opacitySaveTimerRef.current);
      opacitySaveTimerRef.current = window.setTimeout(() => {
        isDraggingOpacityRef.current = false;
        void updateOverlayConfig({ opacity: clamped }).catch(() => null);
      }, 180);
    },
    [isDraggingOpacityRef, setPrefs]
  );

  const updatePref = useCallback(
    async (patch: Partial<OverlayPreferences> & { client_txt_path?: string }) => {
      setPrefs((prev) => mergePreferencePatch(prev, patch));
      forwardPatchToBridge(patch);
      forwardBehaviorPatchToBridge(patch);
      await persistOverlayConfigPatch(patch, setPrefs, setClientLog, flashNotice);
    },
    [flashNotice, setClientLog, setPrefs]
  );

  return { handleOpacityChange, updatePref };
}

function chooseInitialLogPath(prev: string, serverLogPath: string): string {
  if (prev) return prev;
  return serverLogPath ? serverLogPath : "";
}

function applyLoadedOverlayState(
  data: OverlayStateResponse,
  setters: {
    setState: (d: OverlayStateResponse) => void;
    setSelectedSessionId: (id: string) => void;
    setClientLog: (log: ClientLogState) => void;
    setCustomLogPath: React.Dispatch<React.SetStateAction<string>>;
    setPrefs: (p: OverlayPreferences) => void;
    setComparison: (c: OverlayComparisonResult) => void;
    setComparisonRaw: (r: string) => void;
  }
): void {
  setters.setState(data);
  if (data.active_session?.id) setters.setSelectedSessionId(data.active_session.id);
  setters.setClientLog(data.client_log);
  setters.setCustomLogPath((prev) => chooseInitialLogPath(prev, data.client_log.log_path));
  setters.setPrefs(data.preferences);
  if (data.latest_comparison) {
    setters.setComparison(data.latest_comparison);
    setters.setComparisonRaw(pickDefined(data.latest_comparison_raw, ""));
  }
}


function collectOverlayNamesToLocalize(
  comparison: OverlayComparisonResult | null,
  localChanges: OverlayLocalChange[],
  build: OverlayBuildSummary | null | undefined
): string[] {
  return [
    comparison?.candidate.name,
    comparison?.candidate.base_type,
    ...localChanges.flatMap((c) => [c.item, c.replaced]),
    ...(build?.keystones ?? []).map((k) => k.name),
  ].filter((name): name is string => Boolean(name));
}

function useOverlayInitialBootstrap(
  setIsNative: (v: boolean) => void,
  setModeState: (m: OverlayMode) => void,
  loadState: () => Promise<void>
): void {
  useEffect(() => {
    const nativeFlag = detectNativeOverlayFlag();
    setIsNative(nativeFlag);
    if (!nativeFlag) setModeState("drawer");
    void loadState();
  }, [loadState, setIsNative, setModeState]);
}

function useOverlayCoreState() {
  const [isNative, setIsNative] = useState(false);
  const [mode, setModeState] = useState<OverlayMode>("mini");
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("compare");
  const [state, setState] = useState<OverlayStateResponse | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState("");
  const [clientLog, setClientLog] = useState<ClientLogState | null>(null);
  const [prefs, setPrefs] = useState<OverlayPreferences>(DEFAULT_PREFS);
  const [customLogPath, setCustomLogPath] = useState("");
  const [attachComparedFlag, setAttachComparedFlag] = useState(true);
  const selectedSessionIdRef = useRef("");
  const isDraggingOpacityRef = useRef(false);
  const cmpSettersRef = useRef<{ setComparison: (c: OverlayComparisonResult) => void; setComparisonRaw: (r: string) => void } | null>(null);

  const setMode = useCallback((next: OverlayMode) => { setModeState(next); swallowBridge(getBridge()?.set_mode?.(next)); }, []);

  const loadState = useCallback(async (sessionId?: string | null) => {
    const data = await fetchOverlayStateSafe(sessionId);
    if (!data || !cmpSettersRef.current) return;
    applyLoadedOverlayState(data, { setState, setSelectedSessionId, setClientLog, setCustomLogPath, setPrefs, setComparison: cmpSettersRef.current.setComparison, setComparisonRaw: cmpSettersRef.current.setComparisonRaw });
  }, []);

  useEffect(() => { selectedSessionIdRef.current = selectedSessionId; }, [selectedSessionId]);
  useOverlayInitialBootstrap(setIsNative, setModeState, loadState);

  return { isNative, mode, setMode, setModeState, drawerTab, setDrawerTab, state, selectedSessionId, setSelectedSessionId, clientLog, setClientLog, prefs, setPrefs, customLogPath, setCustomLogPath, attachComparedFlag, setAttachComparedFlag, selectedSessionIdRef, isDraggingOpacityRef, cmpSettersRef, loadState };
}

function useGlobalOverlayCommandBridge(
  core: ReturnType<typeof useOverlayCoreState>,
  hotkey: ReturnType<typeof useNativeHotkeyBridge>
) {
  const applyOverlayCommand = useCallback(
    (cmd: string, payload?: Record<string, unknown>) => {
      const handlers: CommandHandlers = {
        setModeState: core.setModeState,
        setDrawerTab: core.setDrawerTab,
        setPrefs: core.setPrefs,
        applyHotkeyResult: hotkey.applyHotkeyResult,
        resetDrawerKey: hotkey.resetDrawerKey,
      };
      if (!handleNavigationCommand(cmd, payload, handlers)) {
        handleSystemCommand(cmd, payload, handlers);
      }
    },
    [core.setDrawerTab, core.setModeState, core.setPrefs, hotkey.applyHotkeyResult, hotkey.resetDrawerKey]
  );

  useEffect(() => {
    window.__poaOverlayCommand = applyOverlayCommand;
    return () => {
      delete window.__poaOverlayCommand;
    };
  }, [applyOverlayCommand]);

  return applyOverlayCommand;
}

function useOverlayRuntimeWiring(core: ReturnType<typeof useOverlayCoreState>) {
  const { statusNotice, flashNotice } = useStatusNotice();
  const hotkey = useNativeHotkeyBridge(core.isNative, flashNotice);
  const cmpCtrl = useOverlayComparisonController({
    selectedSessionIdRef: core.selectedSessionIdRef,
    loadState: core.loadState,
    setAttachCompared: core.setAttachComparedFlag,
    setDrawerTab: core.setDrawerTab,
    setMode: core.setMode,
    setModeState: core.setModeState,
  });
  core.cmpSettersRef.current = { setComparison: cmpCtrl.setComparison, setComparisonRaw: cmpCtrl.setComparisonRaw };

  const loadedBuildForChat = useMemo(() => buildChatContextPayload(core.state?.build), [core.state?.build]);
  const chat = useOverlayChatController({
    selectedSessionId: core.selectedSessionId,
    comparison: cmpCtrl.comparison,
    loadedBuildForChat,
  });

  useEffect(() => {
    chat.setAttachCompared(core.attachComparedFlag);
  }, [chat, core.attachComparedFlag]);

  const applyOverlayCommand = useGlobalOverlayCommandBridge(core, hotkey);
  const applyPrefsToWindow = useWindowPrefsApplier(core.prefs, core.isDraggingOpacityRef, core.setModeState);
  const pendingTimedOut = usePendingTimeoutTracker(
    cmpCtrl.comparison,
    cmpCtrl.comparisonRaw,
    cmpCtrl.compareSeq,
    cmpCtrl.resyncComparison
  );

  useOverlayEventSubscription({
    resyncComparison: cmpCtrl.resyncComparison,
    setClientLog: core.setClientLog,
    applyPrefsToWindow,
    isDraggingOpacityRef: core.isDraggingOpacityRef,
    setPrefs: core.setPrefs,
    clearLocalComparison: cmpCtrl.clearLocalComparison,
    reloadSelectedSession: () => void core.loadState(core.selectedSessionIdRef.current ? core.selectedSessionIdRef.current : null),
    applyBackgroundComparisonUpdate: cmpCtrl.applyBackgroundComparisonUpdate,
    applyFreshComparison: cmpCtrl.applyFreshComparison,
    applyOverlayCommand,
  });
  useEscapeToMini(core.isNative, core.mode, hotkey.isCapturingKey, core.setMode);

  return { statusNotice, flashNotice, hotkey, cmpCtrl, chat, pendingTimedOut };
}


function useOverlaySecondaryActions(
  core: ReturnType<typeof useOverlayCoreState>,
  runtime: ReturnType<typeof useOverlayRuntimeWiring>,
  localChangesCount: number
) {
  const { flashNotice, cmpCtrl, chat } = runtime;
  const buildActions = useBuildAndEquipActions({
    state: core.state,
    selectedSessionId: core.selectedSessionId,
    selectedSessionIdRef: core.selectedSessionIdRef,
    localChangesCount,
    cmpCtrl,
    loadState: core.loadState,
    flashNotice,
  });

  const handleSessionChange = useCallback(
    async (newId: string) => {
      core.setSelectedSessionId(newId);
      await core.loadState(newId);
      if (cmpCtrl.comparisonRaw) void cmpCtrl.handleManualCompare(cmpCtrl.comparisonRaw);
    },
    [cmpCtrl, core]
  );

  const { isStartingChat, handleNewChat } = useNewOverlayChatAction({
    state: core.state,
    selectedSessionId: core.selectedSessionId,
    chat,
    onSessionChange: handleSessionChange,
    flashNotice,
  });

  const prefUpdater = useOverlayPreferenceUpdater({
    setPrefs: core.setPrefs,
    setClientLog: core.setClientLog,
    isDraggingOpacityRef: core.isDraggingOpacityRef,
    flashNotice,
  });

  const askAIAboutComparedItem = useCallback(() => {
    if (!cmpCtrl.comparison) return;
    core.setDrawerTab("chat");
    core.setMode("drawer");
    void chat.sendOverlayPrompt(askAboutComparison(cmpCtrl.comparison).prompt, true);
  }, [chat, cmpCtrl.comparison, core]);

  return { buildActions, handleSessionChange, isStartingChat, handleNewChat, prefUpdater, askAIAboutComparedItem };
}


function bindComparisonCallbacks(cmpCtrl: ReturnType<typeof useOverlayComparisonController>) {
  return {
    comparison: cmpCtrl.comparison,
    comparisonRaw: cmpCtrl.comparisonRaw,
    manualPaste: cmpCtrl.manualPaste,
    setManualPaste: cmpCtrl.setManualPaste,
    compareError: cmpCtrl.compareError,
    isComparing: cmpCtrl.isComparing,
    isEquipping: cmpCtrl.isEquipping,
    equipError: cmpCtrl.equipError,
    handleManualCompare: (raw: string, slot?: string | null) => void cmpCtrl.handleManualCompare(raw, slot),
    handleClearComparison: () => void cmpCtrl.handleClearComparison(),
    handleClipboardButton: () => void cmpCtrl.handleClipboardButton(),
  };
}

function bindBuildAndActionCallbacks(
  actions: ReturnType<typeof useOverlaySecondaryActions>,
  chat: ReturnType<typeof useOverlayChatController>
) {
  const b = actions.buildActions;
  return {
    messages: chat.messages,
    chatInput: chat.chatInput,
    setChatInput: chat.setChatInput,
    isStreaming: chat.isStreaming,
    attachCompared: chat.attachCompared,
    setAttachCompared: chat.setAttachCompared,
    chatScrollRef: chat.chatScrollRef,
    sendOverlayPrompt: (q: string, inc?: boolean) => void chat.sendOverlayPrompt(q, inc),
    stopStream: chat.stopStream,
    isRefreshingPoB: b.isRefreshingPoB,
    confirmRefreshPoB: b.confirmRefreshPoB,
    setConfirmRefreshPoB: b.setConfirmRefreshPoB,
    isUndoingLocal: b.isUndoingLocal,
    localChangesError: b.localChangesError,
    showLocalChanges: b.showLocalChanges,
    setShowLocalChanges: b.setShowLocalChanges,
    runRefreshPoB: () => void b.runRefreshPoB(),
    handleRefreshPoB: b.handleRefreshPoB,
    handleEquipped: () => void b.handleEquipped(),
    handleUndoLocalChanges: () => void b.handleUndoLocalChanges(),
    isStartingChat: actions.isStartingChat,
    handleNewChat: () => void actions.handleNewChat(),
    handleSessionChange: (id: string) => void actions.handleSessionChange(id),
    handleOpacityChange: actions.prefUpdater.handleOpacityChange,
    updatePref: (patch: Parameters<typeof actions.prefUpdater.updatePref>[0]) => void actions.prefUpdater.updatePref(patch),
    askAIAboutComparedItem: actions.askAIAboutComparedItem,
  };
}

export function useOverlayFullViewModel() {
  const { t, ts } = useI18n();
  const core = useOverlayCoreState();
  const runtime = useOverlayRuntimeWiring(core);
  const { statusNotice, hotkey, cmpCtrl, chat, pendingTimedOut } = runtime;
  const localChanges = useMemo(() => core.state?.build?.local_changes ?? [], [core.state?.build?.local_changes]);
  const actions = useOverlaySecondaryActions(core, runtime, localChanges.length);
  const { locName } = useLocalizedGameTexts(collectOverlayNamesToLocalize(cmpCtrl.comparison, localChanges, core.state?.build), []);
  const itemWas = (name: string) => t("local.was", { name: locName(name) });
  const stats = core.state?.build?.pob_stats;

  return {
    t, ts, locName, itemWas, localChanges, statusNotice, pendingTimedOut,
    isNative: core.isNative, mode: core.mode, setMode: core.setMode, drawerTab: core.drawerTab, setDrawerTab: core.setDrawerTab,
    state: core.state, selectedSessionId: core.selectedSessionId, clientLog: core.clientLog, prefs: core.prefs,
    customLogPath: core.customLogPath, setCustomLogPath: core.setCustomLogPath,
    drawerKey: hotkey.drawerKey, isCapturingKey: hotkey.isCapturingKey, startKeyCapture: hotkey.startKeyCapture,
    stopKeyCapture: hotkey.stopKeyCapture, resetDrawerKey: hotkey.resetDrawerKey,
    pobOff: stats?.offence, pobDef: stats?.defence, pobRes: stats?.resistances,
    ...bindComparisonCallbacks(cmpCtrl),
    ...bindBuildAndActionCallbacks(actions, chat),
  };
}
