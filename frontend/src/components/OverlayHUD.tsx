"use client";

import { connectOverlayEvents } from "@/lib/sse";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Clipboard,
  Eye,
  EyeOff,
  GripVertical,
  Heart,
  Loader2,
  Lock,
  MapPin,
  MessageSquare,
  MessageSquarePlus,
  Minus,
  PanelRightOpen,
  RefreshCw,
  Send,
  Shield,
  Square,
  Swords,
  Undo2,
  Unlock,
  X,
} from "lucide-react";
import {
  AttachedBuildElement,
  ClientLogState,
  MobalyticsBuild,
  OverlayComparisonResult,
  OverlayPreferences,
  OverlayStateResponse,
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
import { DrawerHotkey, hotkeyFromEvent } from "@/lib/hotkey";
import { SUPPORT_URL } from "@/lib/settings";
import ComparisonCard from "./ComparisonCard";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { errorText, serverText, translate } from "@/lib/translate";
import { useKeptScroll } from "@/lib/useKeptScroll";
import MarkdownRenderer from "./MarkdownRenderer";

type OverlayMode = "mini" | "compare" | "drawer";
type DrawerTab = "compare" | "chat" | "build";

interface OverlayChatMsg {
  id: string;
  role: "user" | "assistant";
  content: string;
  isStreaming?: boolean;
  error?: string;
}

interface PyWebViewBridge {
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
  pause_hotkey?: (paused: boolean) => Promise<unknown>;
  hide_overlay?: () => Promise<unknown>;
  close_overlay?: () => Promise<unknown>;
}

interface HotkeyResult {
  ok: boolean;
  reason?: string;
  hotkey: DrawerHotkey;
}

declare global {
  interface Window {
    pywebview?: { api?: PyWebViewBridge };
    __poaOverlayCommand?: (cmd: string, payload?: Record<string, unknown>) => void;
  }
}

function getBridge(): PyWebViewBridge | null {
  if (typeof window === "undefined") return null;
  return window.pywebview?.api ?? null;
}

function fmtCompact(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  if (Math.abs(val) >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (Math.abs(val) >= 10_000) return `${(val / 1_000).toFixed(1)}k`;
  return Math.round(val).toLocaleString();
}

export default function OverlayHUD() {
  const { t, ts } = useI18n();
  const [isNative, setIsNative] = useState(false);
  const [drawerKey, setDrawerKey] = useState<string>('"');
  const [isCapturingKey, setIsCapturingKey] = useState(false);
  const [mode, setModeState] = useState<OverlayMode>("mini");
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("compare");

  const [state, setState] = useState<OverlayStateResponse | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
  const [clientLog, setClientLog] = useState<ClientLogState | null>(null);
  const [prefs, setPrefs] = useState<OverlayPreferences>({
    auto_compare_clipboard: true,
    auto_hide_outside_poe2: false,
    opacity: 0.94,
    click_through: false,
  });

  // Comparison state
  const [comparison, setComparison] = useState<OverlayComparisonResult | null>(null);
  const [comparisonRaw, setComparisonRaw] = useState<string>("");
  const [manualPaste, setManualPaste] = useState<string>("");
  const [compareError, setCompareError] = useState<string>("");
  const [isComparing, setIsComparing] = useState<boolean>(false);
  // The background translation of the shown item never reported back (see the pending effect below)
  const [pendingTimedOut, setPendingTimedOut] = useState<boolean>(false);
  // Counts fresh comparisons, so copying the same item again restarts the pending wait
  const [compareSeq, setCompareSeq] = useState<number>(0);

  // "Equipped": the compared item goes into the session build as a local change
  const [isEquipping, setIsEquipping] = useState<boolean>(false);
  const [equipError, setEquipError] = useState<string>("");
  const [isUndoingLocal, setIsUndoingLocal] = useState<boolean>(false);
  const [localChangesError, setLocalChangesError] = useState<string>("");
  const [showLocalChanges, setShowLocalChanges] = useState<boolean>(false);
  const [confirmRefreshPoB, setConfirmRefreshPoB] = useState<boolean>(false);
  const selectedSessionIdRef = useRef<string>("");

  // Sync & settings state
  const [isRefreshingPoB, setIsRefreshingPoB] = useState(false);
  const [statusNotice, setStatusNotice] = useState<string>("");
  const [customLogPath, setCustomLogPath] = useState<string>("");

  // Quick AI Chat state
  const [messages, setMessages] = useState<OverlayChatMsg[]>([]);
  const [chatInput, setChatInput] = useState<string>("");
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [attachCompared, setAttachCompared] = useState<boolean>(true);
  const [isStartingChat, setIsStartingChat] = useState<boolean>(false);
  // The last session made by "New chat", so pressing it again before writing does not make another
  const freshSessionIdRef = useRef<string>("");
  const abortRef = useRef<AbortController | null>(null);
  const turnIdRef = useRef<string | null>(null);
  const { attach: chatScrollRef, follow: followChat } = useKeptScroll(messages);
  const isDraggingOpacityRef = useRef<boolean>(false);
  const opacitySaveTimerRef = useRef<number | null>(null);

  const setMode = useCallback((next: OverlayMode) => {
    setModeState(next);
    const bridge = getBridge();
    if (bridge?.set_mode) {
      bridge.set_mode(next).catch(() => {});
    }
  }, []);

  const flashNotice = useCallback((msg: string) => {
    setStatusNotice(msg);
    window.setTimeout(() => {
      setStatusNotice((prev) => (prev === msg ? "" : prev));
    }, 3200);
  }, []);

  const loadState = useCallback(async (sessionId?: string | null) => {
    try {
      const data = await getOverlayState(sessionId);
      setState(data);
      if (data.active_session?.id) {
        setSelectedSessionId(data.active_session.id);
      }
      setClientLog(data.client_log);
      setCustomLogPath((prev) => prev || data.client_log.log_path || "");
      setPrefs(data.preferences);
      if (data.latest_comparison) {
        setComparison(data.latest_comparison);
        setComparisonRaw(data.latest_comparison_raw || "");
      }
    } catch {
      // Backend might still be warming up
    }
  }, []);

  useEffect(() => {
    selectedSessionIdRef.current = selectedSessionId;
  }, [selectedSessionId]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const nativeFlag = params.get("native") === "1" || Boolean(window.pywebview?.api);
    setIsNative(nativeFlag);
    if (!nativeFlag) {
      // When previewed in a regular browser tab, open the full drawer immediately
      setModeState("drawer");
    }
    loadState();
  }, [loadState]);

  // The drawer hotkey lives in the native overlay process; ask it once the pywebview bridge is ready.
  useEffect(() => {
    if (!isNative) return;
    const load = () => {
      getBridge()
        ?.get_hotkey?.()
        .then((res) => res?.hotkey?.label && setDrawerKey(res.hotkey.label))
        .catch(() => {});
    };
    load();
    window.addEventListener("pywebviewready", load);
    return () => window.removeEventListener("pywebviewready", load);
  }, [isNative]);

  const startKeyCapture = useCallback(() => {
    setIsCapturingKey(true);
    getBridge()?.pause_hotkey?.(true).catch(() => {});
  }, []);

  const stopKeyCapture = useCallback(() => {
    setIsCapturingKey(false);
    getBridge()?.pause_hotkey?.(false).catch(() => {});
  }, []);

  const applyHotkeyResult = useCallback(
    (res: HotkeyResult | undefined) => {
      if (!res) return;
      if (res.hotkey?.label) setDrawerKey(res.hotkey.label);
      flashNotice(res.ok
          ? translate("overlay.key_set", { key: res.hotkey.label })
          : errorText("err.key", res.reason));
    },
    [flashNotice]
  );

  const resetDrawerKey = useCallback(() => {
    getBridge()
      ?.reset_hotkey?.()
      .then(applyHotkeyResult)
      .catch(() => {});
  }, [applyHotkeyResult]);

  // Listening for a new drawer key: the next non-modifier key (with Ctrl/Alt/Shift) becomes the binding; Esc cancels.
  useEffect(() => {
    if (!isCapturingKey) return;
    const onKey = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (e.key === "Escape") {
        stopKeyCapture();
        return;
      }
      const hotkey = hotkeyFromEvent(e);
      if (!hotkey) return;
      setIsCapturingKey(false);
      const bridge = getBridge();
      if (!bridge?.set_hotkey) {
        stopKeyCapture();
        return;
      }
      bridge
        .set_hotkey(hotkey.vk, hotkey.mods, hotkey.label)
        .then((res) => {
          applyHotkeyResult(res);
          if (!res?.ok) bridge.pause_hotkey?.(false).catch(() => {});
        })
        .catch(() => stopKeyCapture());
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [isCapturingKey, stopKeyCapture, applyHotkeyResult]);

  const applyOverlayCommand = useCallback(
    (cmd: string, payload?: Record<string, unknown>) => {
      if (cmd === "toggle_drawer") {
        const target = (payload?.mode as OverlayMode) || "drawer";
        setModeState(target);
      } else if (cmd === "open_compare") {
        setDrawerTab("compare");
        setModeState("drawer");
      } else if (cmd === "open_chat") {
        setDrawerTab("chat");
        setModeState("drawer");
      } else if (cmd === "toggle_click_through") {
        const locked = Boolean(payload?.click_through);
        setPrefs((p) => ({ ...p, click_through: locked }));
        if (locked) setModeState("mini");
      } else if (cmd === "collapse") {
        setModeState("mini");
      } else if (cmd === "set_drawer_key") {
        const key = payload as unknown as DrawerHotkey | undefined;
        if (key) {
          getBridge()
            ?.set_hotkey?.(key.vk, key.mods, key.label)
            .then(applyHotkeyResult)
            .catch(() => {});
        }
      } else if (cmd === "reset_drawer_key") {
        resetDrawerKey();
      } else if (cmd === "quit") {
        getBridge()?.close_overlay?.().catch(() => {});
      }
    },
    [applyHotkeyResult, resetDrawerKey]
  );

  // Settings can also be changed in the main app: only this window can apply them to itself
  const prefsRef = useRef(prefs);
  useEffect(() => {
    prefsRef.current = prefs;
  }, [prefs]);
  const applyPrefsToWindow = useCallback((next: OverlayPreferences) => {
    const bridge = getBridge();
    const current = prefsRef.current;
    if (!bridge) return;
    if (next.opacity !== current.opacity && !isDraggingOpacityRef.current) {
      bridge.set_opacity?.(next.opacity).catch(() => {});
    }
    if (next.auto_hide_outside_poe2 !== current.auto_hide_outside_poe2) {
      bridge.set_auto_hide?.(next.auto_hide_outside_poe2).catch(() => {});
    }
    if (next.auto_compare_clipboard !== current.auto_compare_clipboard) {
      bridge.set_auto_compare?.(next.auto_compare_clipboard).catch(() => {});
    }
    if (next.click_through !== current.click_through) {
      bridge.set_click_through?.(next.click_through).catch(() => {});
      if (next.click_through) setModeState("mini");
    }
  }, []);

  // Register direct 0ms JS command receiver for native pywebview hotkey calls
  useEffect(() => {
    window.__poaOverlayCommand = applyOverlayCommand;
    return () => {
      delete window.__poaOverlayCommand;
    };
  }, [applyOverlayCommand]);

  // Fetch the server's current comparison for the item on the card. Used when the event stream
  // (re)connects and while a translation is pending, so a missed "update" event cannot leave the
  // card on "translating" forever. Never opens a card or switches to another item.
  const resyncComparison = useCallback(async () => {
    try {
      const data = await getOverlayState();
      const latest = data.latest_comparison;
      const raw = data.latest_comparison_raw || "";
      if (!latest) return;
      setComparisonRaw((prevRaw) => {
        if (prevRaw && prevRaw === raw) setComparison(latest);
        return prevRaw;
      });
    } catch {
      // Backend unreachable: the next reconnect tries again
    }
  }, []);

  // While character DPS is pending: re-check every 15 s, and stop waiting once the server's own
  // limit has passed.
  const pendingTimeoutS = comparison?.character_pending
    ? comparison.character_pending_timeout_s ?? 195
    : 0;
  useEffect(() => {
    setPendingTimedOut(false);
    if (!pendingTimeoutS) return;
    const poll = window.setInterval(resyncComparison, 15000);
    const giveUp = window.setTimeout(() => {
      resyncComparison().finally(() => setPendingTimedOut(true));
    }, (pendingTimeoutS + 10) * 1000);
    return () => {
      window.clearInterval(poll);
      window.clearTimeout(giveUp);
    };
  }, [comparisonRaw, compareSeq, pendingTimeoutS, resyncComparison]);

  // Live SSE subscription for clipboard item compares, Client.txt zone/level updates, and global hotkeys
  useEffect(() => {
    const es = connectOverlayEvents(getOverlayEventsUrl(), (rawData) => {
      const ev = { data: rawData };
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "connected") {
          // First frame of every (re)connection: catch up on anything published while offline
          resyncComparison();
        } else if (msg.type === "client_log" && msg.payload) {
          setClientLog(msg.payload as ClientLogState);
        } else if (msg.type === "preferences" && msg.payload) {
          const incoming = msg.payload as OverlayPreferences;
          applyPrefsToWindow(incoming);
          setPrefs((prev) =>
            isDraggingOpacityRef.current
              ? { ...incoming, opacity: prev.opacity }
              : incoming
          );
        } else if (msg.type === "comparison_cleared") {
          setComparison(null);
          setComparisonRaw("");
          setManualPaste("");
          setCompareError("");
          setEquipError("");
        } else if (msg.type === "build_updated") {
          // An item was equipped (here or by the chat assistant), undone, or replaced by Refresh PoB2
          loadState(selectedSessionIdRef.current || null);
        } else if (msg.type === "item_compared" && msg.payload?.comparison && msg.payload?.update) {
          // Background result (e.g. PoB2 character DPS of a translated item): refresh the card only
          // while it still shows the same item, without reopening a popup the player closed.
          const raw = msg.payload.raw_text || "";
          setComparisonRaw((prevRaw) => {
            if (prevRaw === raw) setComparison(msg.payload.comparison as OverlayComparisonResult);
            return prevRaw;
          });
        } else if (msg.type === "item_compared" && msg.payload?.comparison) {
          setComparison(msg.payload.comparison as OverlayComparisonResult);
          setComparisonRaw(msg.payload.raw_text || "");
          setCompareSeq((n) => n + 1);
          setCompareError("");
          setEquipError("");
          setAttachCompared(true);
          setDrawerTab("compare");
          setModeState((prev) => (prev === "drawer" ? "drawer" : "compare"));
        } else if (msg.type === "overlay_command" && msg.payload?.command) {
          applyOverlayCommand(msg.payload.command as string, msg.payload.payload);
        }
      } catch {
        // Ignore malformed keepalive frames
      }
    });

    return () => {
      es.close();
    };
  }, [applyOverlayCommand, applyPrefsToWindow, loadState, resyncComparison]);

  // ESC collapses popup/drawer back to Mini HUD when running inside native WebView2
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && isNative && mode !== "mini" && !isCapturingKey) {
        setMode("mini");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isNative, mode, setMode, isCapturingKey]);

  const handleManualCompare = useCallback(
    async (raw: string, slotOverride?: string | null) => {
      const cleaned = raw.trim();
      if (!cleaned) return;
      setIsComparing(true);
      setCompareError("");
      setEquipError("");
      try {
        const res = await compareOverlayItem(cleaned, {
          // The ref, not the state: after a session switch this still runs with the old closure
          sessionId: selectedSessionIdRef.current || null,
          slotOverride: slotOverride || null,
          source: "manual",
        });
        setComparison(res.comparison);
        setComparisonRaw(cleaned);
        setCompareSeq((n) => n + 1);
        setManualPaste("");
        setAttachCompared(true);
      } catch (err) {
        setCompareError(errorText("err.parse", err));
        // The selected session was deleted meanwhile: pick up the session list again
        if (err instanceof Error && /session does not exist/i.test(err.message)) void loadState(null);
      } finally {
        setIsComparing(false);
      }
    },
    [loadState]
  );

  const handleClearComparison = useCallback(async () => {
    setComparison(null);
    setComparisonRaw("");
    setManualPaste("");
    setCompareError("");
    setEquipError("");
    try {
      await clearOverlayComparison();
    } catch {
      // Local state already cleared
    }
  }, []);

  const handleClipboardButton = useCallback(async () => {
    const bridge = getBridge();
    if (bridge?.compare_clipboard_now) {
      const res = await bridge.compare_clipboard_now();
      if (!res?.ok) {
        setCompareError(serverText(res?.reason || "Clipboard does not contain a PoE 2 Ctrl+C item."));
        setDrawerTab("compare");
        setMode("drawer");
      }
      return;
    }
    if (navigator.clipboard?.readText) {
      try {
        const text = await navigator.clipboard.readText();
        await handleManualCompare(text);
      } catch {
        setCompareError(translate("overlay.clip_blocked"));
      }
    }
  }, [handleManualCompare, setMode]);

  const localChanges = useMemo(() => state?.build?.local_changes ?? [], [state?.build?.local_changes]);

  const runRefreshPoB = useCallback(async () => {
    setConfirmRefreshPoB(false);
    setIsRefreshingPoB(true);
    try {
      const res = await syncLocalPoB2Build(selectedSessionId || undefined);
      await loadState(res.session?.id || selectedSessionId);
      flashNotice(
        res.replaced_local_changes
          ? translate("overlay.synced_replaced", { n: res.replaced_local_changes })
          : translate("overlay.synced")
      );
    } catch (err) {
      flashNotice(errorText("err.refresh", err));
    } finally {
      setIsRefreshingPoB(false);
    }
  }, [flashNotice, loadState, selectedSessionId]);

  // Refresh PoB2 replaces items equipped from the overlay: ask first when there are any
  const handleRefreshPoB = useCallback(() => {
    if (localChanges.length > 0) {
      setConfirmRefreshPoB(true);
      return;
    }
    runRefreshPoB();
  }, [localChanges.length, runRefreshPoB]);

  // The player equipped the compared item in game: put it into the build it was compared against
  const handleEquipped = useCallback(async () => {
    const slot = comparison?.matched_slot;
    const sessionId = comparison?.session_id;
    if (!comparison || !slot || !sessionId || !comparisonRaw || isEquipping) return;
    setIsEquipping(true);
    setEquipError("");
    try {
      const res = await equipOverlayItem(sessionId, comparisonRaw, slot);
      if (res.comparison) setComparison(res.comparison);
      await loadState(selectedSessionIdRef.current || sessionId);
    } catch (err) {
      setEquipError(errorText("err.equip", err));
    } finally {
      setIsEquipping(false);
    }
  }, [comparison, comparisonRaw, isEquipping, loadState]);

  const handleUndoLocalChanges = useCallback(async () => {
    const sessionId = state?.active_session?.id;
    if (!sessionId || isUndoingLocal) return;
    setIsUndoingLocal(true);
    setLocalChangesError("");
    try {
      const res = await undoOverlayLocalChanges(sessionId);
      await loadState(sessionId);
      setShowLocalChanges(false);
      flashNotice(serverText(res.message));
    } catch (err) {
      setLocalChangesError(errorText("err.undo", err));
    } finally {
      setIsUndoingLocal(false);
    }
  }, [flashNotice, isUndoingLocal, loadState, state?.active_session?.id]);

  const handleSessionChange = useCallback(
    async (newId: string) => {
      setSelectedSessionId(newId);
      await loadState(newId);
      if (comparisonRaw) {
        handleManualCompare(comparisonRaw);
      }
    },
    [comparisonRaw, handleManualCompare, loadState]
  );

  // A new session of the same build: the CLI starts over with a small context and the full build
  const handleNewChat = useCallback(async () => {
    if (isStreaming || isStartingChat) return;
    if (messages.length === 0 && freshSessionIdRef.current && freshSessionIdRef.current === selectedSessionId) {
      flashNotice(translate("overlay.new_chat_already"));
      return;
    }
    setIsStartingChat(true);
    try {
      const current = state?.active_session;
      const envKey = current?.env_key || "general";
      const created = await createSession(
        envKey === "general" ? "New Build Session" : `${current?.env_title} — New Chat`,
        undefined,
        envKey,
        current?.env_title || "General"
      );
      freshSessionIdRef.current = created.id;
      setMessages([]);
      setChatInput("");
      await handleSessionChange(created.id);
      flashNotice(translate("overlay.new_chat_started"));
    } catch (err) {
      flashNotice(errorText("err.new_chat", err));
    } finally {
      setIsStartingChat(false);
    }
  }, [
    flashNotice,
    handleSessionChange,
    isStartingChat,
    isStreaming,
    messages.length,
    selectedSessionId,
    state?.active_session,
  ]);

  const handleOpacityChange = useCallback((nextOpacity: number) => {
    const clamped = Math.max(0.35, Math.min(1, nextOpacity));
    isDraggingOpacityRef.current = true;
    // Update slider thumb immediately (zero lag!)
    setPrefs((prev) => ({ ...prev, opacity: clamped }));
    const bridge = getBridge();
    if (bridge?.set_opacity) {
      bridge.set_opacity(clamped).catch(() => {});
    }
    if (opacitySaveTimerRef.current) {
      window.clearTimeout(opacitySaveTimerRef.current);
    }
    opacitySaveTimerRef.current = window.setTimeout(() => {
      isDraggingOpacityRef.current = false;
      updateOverlayConfig({ opacity: clamped }).catch(() => {});
    }, 180);
  }, []);

  const updatePref = useCallback(
    async (patch: Partial<OverlayPreferences> & { client_txt_path?: string }) => {
      // Optimistic synchronous state update so checkboxes/toggles respond instantly
      setPrefs((prev) => ({
        ...prev,
        ...(patch.auto_compare_clipboard !== undefined
          ? { auto_compare_clipboard: patch.auto_compare_clipboard }
          : {}),
        ...(patch.auto_hide_outside_poe2 !== undefined
          ? { auto_hide_outside_poe2: patch.auto_hide_outside_poe2 }
          : {}),
        ...(patch.opacity !== undefined ? { opacity: patch.opacity } : {}),
        ...(patch.click_through !== undefined
          ? { click_through: patch.click_through }
          : {}),
      }));
      const bridge = getBridge();
      if (patch.opacity !== undefined && bridge?.set_opacity) {
        bridge.set_opacity(patch.opacity).catch(() => {});
      }
      if (patch.click_through !== undefined && bridge?.set_click_through) {
        bridge.set_click_through(patch.click_through).catch(() => {});
      }
      if (patch.auto_compare_clipboard !== undefined && bridge?.set_auto_compare) {
        bridge.set_auto_compare(patch.auto_compare_clipboard).catch(() => {});
      }
      if (patch.auto_hide_outside_poe2 !== undefined && bridge?.set_auto_hide) {
        bridge.set_auto_hide(patch.auto_hide_outside_poe2).catch(() => {});
      }
      try {
        const res = await updateOverlayConfig(patch);
        setPrefs(res.preferences);
        setClientLog(res.client_log);
        if (patch.client_txt_path !== undefined) {
          flashNotice(
            translate(res.client_log.found ? "overlay.log_connected" : "overlay.log_missing")
          );
        }
      } catch (err) {
        // e.g. a log path that is not an existing Client.txt (HTTP 400 with the reason)
        flashNotice(
          errorText("err.save", patch.client_txt_path !== undefined ? err : undefined)
        );
      }
    },
    [flashNotice]
  );

  const loadedBuildForChat: Record<string, unknown> | null = useMemo(() => {
    if (!state?.build) return null;
    const buildPayload: MobalyticsBuild = {
      url: state.build.url,
      title: state.build.title,
      author: "",
      tags: [],
      guide_notes: state.build.guide_notes || "",
      pob_stats: state.build.pob_stats,
      pob_config: state.build.pob_config,
      variants: [
        {
          id: "active",
          title: state.build.title,
          items: state.build.items,
          swap_items: state.build.swap_items,
          skills: state.build.skills,
          passives: {
            total_selected: state.build.keystones.length + state.build.notables.length,
            selected_ids: [],
            keystones: state.build.keystones,
            notables: state.build.notables,
          },
        },
      ],
    };
    return buildPayload as unknown as Record<string, unknown>;
  }, [state?.build]);

  const sendOverlayPrompt = useCallback(
    async (promptText: string, includeComparedItem = attachCompared) => {
      const trimmed = promptText.trim();
      if (!trimmed || isStreaming) return;

      const userId = `u-${Date.now()}`;
      const assistantId = `a-${Date.now() + 1}`;
      const nextHistory = [
        ...messages.map((m) => ({ role: m.role, content: m.content })),
        { role: "user" as const, content: trimmed },
      ];

      const attachedElements: AttachedBuildElement[] = [];
      if (includeComparedItem && comparison) {
        attachedElements.push(comparisonElement(comparison));
      }

      followChat();
      setMessages((prev) => [
        ...prev,
        { id: userId, role: "user", content: trimmed },
        { id: assistantId, role: "assistant", content: "", isStreaming: true },
      ]);
      setChatInput("");
      setIsStreaming(true);

      const controller = new AbortController();
      abortRef.current = controller;
      const turnId = crypto.randomUUID();
      turnIdRef.current = turnId;

      try {
        await streamChat(
          nextHistory,
          "auto",
          "wiki_only",
          (ev) => {
            if (ev.type === "token") {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId ? { ...m, content: m.content + ev.text } : m
                )
              );
            } else if (ev.type === "error") {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId
                    ? { ...m, error: errorText("err.chat", ev.message), isStreaming: false }
                    : m
                )
              );
            } else if (ev.type === "done") {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId ? { ...m, isStreaming: false } : m
                )
              );
            }
          },
          controller.signal,
          selectedSessionId || undefined,
          attachedElements.length > 0 ? attachedElements : undefined,
          loadedBuildForChat,
          undefined,
          turnId
        );
      } catch (err) {
        if ((err as Error)?.name !== "AbortError") {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId
                ? {
                    ...m,
                    error: errorText("err.chat", err),
                    isStreaming: false,
                  }
                : m
            )
          );
        }
      } finally {
        setIsStreaming(false);
        abortRef.current = null;
      }
    },
    [
      attachCompared,
      comparison,
      followChat,
      isStreaming,
      loadedBuildForChat,
      messages,
      selectedSessionId,
    ]
  );

  const askAIAboutComparedItem = useCallback(() => {
    if (!comparison) return;
    setDrawerTab("chat");
    setMode("drawer");
    sendOverlayPrompt(askAboutComparison(comparison).prompt, true);
  }, [comparison, sendOverlayPrompt, setMode]);

  const pobOff = state?.build?.pob_stats?.offence;
  const pobDef = state?.build?.pob_stats?.defence;
  const pobRes = state?.build?.pob_stats?.resistances;

  const { locName } = useLocalizedGameTexts(
    [
      comparison?.candidate.name,
      comparison?.candidate.base_type,
      ...localChanges.flatMap((c) => [c.item, c.replaced]),
      ...(state?.build?.keystones ?? []).map((k) => k.name),
    ].filter((name): name is string => Boolean(name)),
    []
  );
  const itemWas = (name: string) => t("local.was", { name: locName(name) });

  const renderResBadge = (label: string, val: number | null | undefined, color: string) => {
    if (val === null || val === undefined) return null;
    const low = label !== "Ch" && val < 75;
    return (
      <span
        className={`inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
          low
            ? "border border-rose-500/50 bg-rose-500/20 text-rose-200"
            : "border border-[#2e1b1d] bg-[#140b0c] " + color
        }`}
        title={`${ts(`${{ F: "Fire", C: "Cold", L: "Lightning" }[label] ?? "Chaos"} res`)}: ${val}%`}
      >
        <span className="opacity-70">{label}</span>
        <span>{val}%</span>
      </span>
    );
  };

  // Items equipped from the overlay or the chat since the last PoB2 import, with the undo control
  const renderLocalChanges = () => {
    if (localChanges.length === 0) return null;
    const summary = localChanges
      .map((c) => `${ts(c.slot_label)}: ${locName(c.item)}${c.replaced ? ` (${itemWas(c.replaced)})` : ""}`)
      .join("\n");
    return (
      <div className="border-b border-[#4a3720] bg-[#17100a] px-3 py-1.5 text-[11px]" data-local-changes={localChanges.length}>
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setShowLocalChanges((v) => !v)}
            title={summary}
            className="shrink-0 rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-amber-200 transition hover:border-amber-400"
          >
            {t("local.title", { n: localChanges.length })}
          </button>
          <span className="min-w-0 flex-1 truncate text-[10.5px] text-[#a08a7f]">
            {t("local.unsaved")}
          </span>
          <button
            type="button"
            disabled={isUndoingLocal}
            onClick={handleUndoLocalChanges}
            title={t("local.undo_tip")}
            className="inline-flex shrink-0 items-center gap-1 rounded border border-[#543427] bg-[#1a0e10] px-1.5 py-0.5 text-[10.5px] font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
          >
            {isUndoingLocal ? <Loader2 className="h-3 w-3 animate-spin" /> : <Undo2 className="h-3 w-3" />}
            {t("local.undo_all")}
          </button>
        </div>
        {showLocalChanges && (
          <ul className="mt-1.5 space-y-0.5 text-[10.5px] text-[#d6c9bf]">
            {localChanges.map((c, i) => (
              <li key={`${c.slot}-${c.at}-${i}`} className="leading-snug">
                <span className="text-[#c9a86a]">{ts(c.slot_label)}:</span> {locName(c.item)}
                {c.replaced ? <span className="text-[#8f7c77]"> ({itemWas(c.replaced)})</span> : null}
              </li>
            ))}
          </ul>
        )}
        {localChangesError && <div className="mt-1 text-[10.5px] text-rose-300">{localChangesError}</div>}
      </div>
    );
  };

  // =========================================================================
  // RENDER MODE 1: ULTRA-COMPACT MINI FLOATING HUD PILL (340 x 38)
  // =========================================================================
  if (mode === "mini") {
    return (
      <div
        className={`flex h-screen w-screen items-center justify-between gap-1.5 overflow-hidden border px-2 select-none ${
          prefs.click_through
            ? "border-[#dfba78]/35 bg-[#0b0607]/85"
            : "border-[#543427] bg-[#0b0607]/95"
        }`}
      >
        {/* Draggable handle + Zone / DPS */}
        <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-1.5 active:cursor-grabbing">
          <GripVertical className="h-3 w-3 shrink-0 text-[#8a7066]" />
          {clientLog?.zone ? (
            <span className="flex min-w-0 items-center gap-1 truncate text-[11px] font-medium text-[#f2e8dc]">
              <MapPin className="h-2.5 w-2.5 shrink-0 text-[#dfba78]" />
              <span className="truncate">{clientLog.zone}</span>
              {clientLog.area_level ? (
                <span className="shrink-0 font-mono text-[10px] text-[#dfba78]">
                  L{clientLog.area_level}
                </span>
              ) : null}
            </span>
          ) : (
            <span className="truncate font-serif text-[11px] font-semibold tracking-wide text-[#dfba78]">
              PoA HUD
            </span>
          )}
          {pobOff?.dps ? (
            <span className="shrink-0 font-mono text-[10.5px] font-semibold text-[#f3cf88]">
              · {fmtCompact(pobOff.dps)}
              {pobOff.dps_without_barrage ? (
                <span className="font-normal text-[#b49f99]" title={`${t("stats.no_barrage")}. ${t("stats.no_barrage_hint")}`}>
                  {" "}/ {fmtCompact(pobOff.dps_without_barrage)}
                </span>
              ) : null}
            </span>
          ) : null}
        </div>

        {/* Compact Controls */}
        <div className="flex shrink-0 items-center gap-1">
          {prefs.click_through ? (
            <span
              className="flex items-center gap-1 rounded border border-[#dfba78]/35 bg-[#1b110d] px-1.5 py-0.5 font-mono text-[10px] text-[#dfba78]"
              title={t("overlay.locked_tip", { key: drawerKey })}
            >
              <Lock className="h-2.5 w-2.5" />
              {drawerKey}
            </span>
          ) : (
            <>
              <button
                type="button"
                onClick={handleClipboardButton}
                title={t("overlay.compare_clip")}
                className="flex items-center gap-1 rounded border border-[#3a2224] bg-[#160c0d] px-1.5 py-0.5 text-[10.5px] font-medium text-[#dfba78] transition hover:border-[#dfba78]/70 hover:bg-[#221214]"
              >
                <Swords className="h-2.5 w-2.5" />
              </button>
              <button
                type="button"
                onClick={() => setMode("drawer")}
                title={t("overlay.open_drawer", { key: drawerKey })}
                className="flex items-center gap-1 rounded border border-[#a83234] bg-[#8e2527] px-1.5 py-0.5 text-[10.5px] font-semibold text-[#fff7ef] transition hover:bg-[#a92e30]"
              >
                <PanelRightOpen className="h-2.5 w-2.5" />
                <span className="font-mono text-[10px]">{drawerKey}</span>
              </button>
              <button
                type="button"
                onClick={() => updatePref({ click_through: true })}
                title={t("overlay.lock_tip", { key: drawerKey })}
                className="rounded p-0.5 text-[#998680] hover:text-[#dfba78]"
              >
                <Unlock className="h-3 w-3" />
              </button>
              {isNative && (
                <button
                  type="button"
                  onClick={() => getBridge()?.close_overlay?.()}
                  title={t("overlay.quit")}
                  className="rounded p-0.5 text-[#998680] hover:text-rose-300"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </>
          )}
        </div>
      </div>
    );
  }

  // =========================================================================
  // SHARED COMPARISON CARD COMPONENT (used in both Compare Popup & Drawer)
  // =========================================================================
  const renderComparisonCard = () => {
    if (!comparison) {
      return (
        <div className="rounded-lg border border-dashed border-[#3b2224] bg-[#100809]/80 p-4 text-center">
          <Swords className="mx-auto mb-2 h-6 w-6 text-[#dfba78]/70" />
          <p className="text-xs font-semibold text-[#efe6da]">
            {t("overlay.hover_hint")}
          </p>
          <p className="mt-1 text-[11px] text-[#a69590]">
            {t("overlay.hover_body")}
          </p>
          <button
            type="button"
            onClick={handleClipboardButton}
            className="mt-3 inline-flex items-center gap-1.5 rounded-md border border-[#5c392a] bg-[#1b0f11] px-3 py-1.5 text-xs font-medium text-[#dfba78] hover:border-[#dfba78]"
          >
            <Clipboard className="h-3.5 w-3.5" />
            {t("overlay.read_clip")}
          </button>
        </div>
      );
    }

    return (
      <ComparisonCard
        comparison={comparison}
        rawText={comparisonRaw}
        pendingTimedOut={pendingTimedOut}
        isEquipping={isEquipping}
        equipError={equipError}
        onSelectSlot={(slot) => handleManualCompare(comparisonRaw, slot)}
        onClear={handleClearComparison}
        onEquip={handleEquipped}
        onAskAI={askAIAboutComparedItem}
      />
    );
  };

  // =========================================================================
  // RENDER MODE 2: INSTANT ITEM COMPARE POPUP
  // =========================================================================
  if (mode === "compare") {
    return (
      <div className="flex h-screen w-screen flex-col overflow-hidden rounded-xl border border-[#5c392a] bg-[#0b0607]/95 text-[#efe6da] shadow-2xl backdrop-blur-md">
        <div className="flex items-center justify-between border-b border-[#2e1a1c] bg-[#12090a] px-3 py-2">
          <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-1.5 active:cursor-grabbing">
            <GripVertical className="h-3.5 w-3.5 shrink-0 text-[#7d6862]" />
            <Swords className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
            <span className="truncate font-serif text-xs font-semibold tracking-wide text-[#dfba78]">
              {t("overlay.live_compare")}
            </span>
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => {
                setDrawerTab("compare");
                setMode("drawer");
              }}
              title={t("overlay.expand_tip", { key: drawerKey })}
              className="rounded border border-[#3a2224] bg-[#180d0e] px-2 py-0.5 text-[10.5px] font-medium text-[#d6c9bf] hover:border-[#dfba78] hover:text-[#dfba78]"
            >
              {t("overlay.drawer")}
            </button>
            <button
              type="button"
              onClick={() => setMode("mini")}
              title={t("overlay.minimize")}
              className="rounded p-1 text-[#9a8680] hover:bg-[#1e1012] hover:text-[#efe6da]"
            >
              <Minus className="h-3.5 w-3.5" />
            </button>
            {isNative && (
              <button
                type="button"
                onClick={() => getBridge()?.close_overlay?.()}
                title={t("overlay.quit")}
                className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>

        {renderLocalChanges()}
        <div className="flex-1 overflow-y-auto p-3">{renderComparisonCard()}</div>

        <div className="flex items-center justify-between border-t border-[#241416] bg-[#0e0708] px-3 py-1.5 font-mono text-[10px] text-[#7f6d68]">
          <span>Esc: {t("overlay.mini_hud")} · {drawerKey}: {t("overlay.drawer")} · Ctrl+C: {t("overlay.auto_compare_short")}</span>
          <span>{t("overlay.tos_safe")}</span>
        </div>
      </div>
    );
  }

  // =========================================================================
  // RENDER MODE 3: FULL OVERLAY DRAWER (Alt+A)
  // =========================================================================
  return (
    <div
      className={`flex flex-col overflow-hidden bg-[#0b0607]/95 text-[#efe6da] backdrop-blur-md ${
        isNative
          ? "h-screen w-screen rounded-xl border border-[#5c392a] shadow-2xl"
          : "mx-auto my-4 h-[min(760px,calc(100vh-32px))] w-[min(490px,calc(100vw-24px))] rounded-xl border border-[#5c392a] shadow-2xl"
      }`}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-[#2e1a1c] bg-[#12090a] px-3 py-2">
        <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-2 active:cursor-grabbing">
          <GripVertical className="h-3.5 w-3.5 shrink-0 text-[#7d6862]" />
          <span className="truncate font-serif text-xs font-semibold tracking-wide text-[#dfba78]">
            Path of Assistant Overlay
          </span>
          {clientLog?.zone && (
            <span className="flex min-w-0 items-center gap-1 truncate rounded border border-[#321e20] bg-[#190e10] px-1.5 py-0.5 text-[10.5px] text-[#d6c9bf]">
              <MapPin className="h-2.5 w-2.5 shrink-0 text-[#dfba78]" />
              <span className="truncate">{clientLog.zone}</span>
              {clientLog.area_level ? (
                <span className="font-mono text-[#dfba78]">L{clientLog.area_level}</span>
              ) : null}
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => setMode("mini")}
            title={t("overlay.minimize")}
            className="rounded p-1 text-[#9a8680] hover:bg-[#1e1012] hover:text-[#efe6da]"
          >
            <Minus className="h-3.5 w-3.5" />
          </button>
          {isNative && (
            <button
              type="button"
              onClick={() => getBridge()?.close_overlay?.()}
              title={t("overlay.quit")}
              className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Live PoB2 Stat Strip */}
      <div className="flex flex-wrap items-center justify-between gap-1.5 border-b border-[#241416] bg-[#0f0809] px-3 py-1.5">
        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
          {pobOff?.dps ? (
            <span className="font-semibold text-[#f3cf88]">
              DPS {fmtCompact(pobOff.dps)}
              {pobOff.dps_without_barrage ? (
                <span className="font-normal text-[#b49f99]" title={t("stats.no_barrage_hint")}>
                  {" "}({t("stats.no_barrage")} {fmtCompact(pobOff.dps_without_barrage)})
                </span>
              ) : null}
            </span>
          ) : (
            <span className="text-[#8a7671]">{t("overlay.no_build")}</span>
          )}
          {pobDef?.life ? (
            <span className="text-[#ef8a8a]">{ts("Life")} {fmtCompact(pobDef.life)}</span>
          ) : null}
          {pobDef?.energy_shield ? (
            <span className="text-[#8fc7f8]">ES {fmtCompact(pobDef.energy_shield)}</span>
          ) : null}
          {pobDef?.ehp ? (
            <span className="text-[#d6c9bf]">EHP {fmtCompact(pobDef.ehp)}</span>
          ) : null}
        </div>
        <div className="flex items-center gap-1">
          {renderResBadge("F", pobRes?.fire, "text-[#f28c6b]")}
          {renderResBadge("C", pobRes?.cold, "text-[#7cc7f7]")}
          {renderResBadge("L", pobRes?.lightning, "text-[#f5db73]")}
          {renderResBadge("Ch", pobRes?.chaos, "text-[#d8b4fe]")}
        </div>
      </div>

      {renderLocalChanges()}

      {/* Navigation Tabs */}
      <div className="grid grid-cols-3 border-b border-[#2a1719] bg-[#110809] text-xs font-medium">
        {(
          [
            { id: "compare", label: t("overlay.tab_compare"), icon: Swords },
            { id: "chat", label: t("overlay.tab_ai"), icon: MessageSquare },
            { id: "build", label: t("overlay.tab_build"), icon: Shield },
          ] as const
        ).map((tab) => {
          const Icon = tab.icon;
          const active = drawerTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setDrawerTab(tab.id)}
              className={`flex items-center justify-center gap-1.5 border-b-2 py-2 transition ${
                active
                  ? "border-[#dfba78] bg-[#190e10] text-[#dfba78]"
                  : "border-transparent text-[#9d8a84] hover:text-[#efe6da]"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {statusNotice && (
        <div className="flex items-center gap-1.5 border-b border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-[11px] text-emerald-200">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          <span>{statusNotice}</span>
        </div>
      )}

      {/* TAB 1: ITEM COMPARE */}
      {drawerTab === "compare" && (
        <div className="flex-1 space-y-3 overflow-y-auto p-3">
          {renderComparisonCard()}

          {compareError && (
            <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-200">
              {compareError}
            </div>
          )}

          <div className="rounded-lg border border-[#2c191b] bg-[#100809] p-2.5">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-[11px] font-semibold text-[#c5b4ad]">
                {t("overlay.manual")}
              </span>
              <div className="flex items-center gap-2">
                {manualPaste && (
                  <button
                    type="button"
                    onClick={() => setManualPaste("")}
                    className="text-[11px] text-[#9b8984] hover:text-rose-200"
                  >
                    {t("common.clear")}
                  </button>
                )}
                <button
                  type="button"
                  onClick={handleClipboardButton}
                  className="inline-flex items-center gap-1 text-[11px] text-[#dfba78] hover:underline"
                >
                  <Clipboard className="h-3 w-3" />
                  {t("overlay.read_clip")}
                </button>
              </div>
            </div>
            <textarea
              value={manualPaste}
              onChange={(e) => setManualPaste(e.target.value)}
              onPaste={(e) => {
                const pasted = e.clipboardData.getData("text");
                if (pasted.includes("--------")) {
                  window.setTimeout(() => handleManualCompare(pasted), 20);
                }
              }}
              placeholder={t("overlay.manual_placeholder")}
              className="h-20 w-full resize-none rounded border border-[#351f21] bg-[#080405] p-2 font-mono text-[11px] text-[#e6dfd7] placeholder:text-[#6d5c57] focus:border-[#dfba78] focus:outline-none"
            />
            <button
              type="button"
              disabled={isComparing || !manualPaste.trim()}
              onClick={() => handleManualCompare(manualPaste)}
              className="mt-1.5 flex w-full items-center justify-center gap-1.5 rounded border border-[#4c2d23] bg-[#1a0e10] py-1.5 text-xs font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
            >
              {isComparing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Swords className="h-3.5 w-3.5" />
              )}
              {t("overlay.compare_btn")}
            </button>
          </div>
        </div>
      )}

      {/* TAB 2: QUICK AI CHAT */}
      {drawerTab === "chat" && (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex items-center justify-between gap-2 border-b border-[#241416] px-3 py-1.5">
            <span className="min-w-0 truncate text-[11px] text-[#9b8984]">
              {state?.active_session?.env_title || t("overlay.no_build")}
            </span>
            <button
              type="button"
              disabled={isStreaming || isStartingChat}
              onClick={handleNewChat}
              title={t("overlay.new_chat_tip")}
              className="inline-flex shrink-0 items-center gap-1 rounded border border-[#543427] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78] disabled:opacity-50"
            >
              {isStartingChat ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <MessageSquarePlus className="h-3 w-3" />
              )}
              {t("nav.new_chat")}
            </button>
          </div>
          <div ref={chatScrollRef} className="flex-1 space-y-2.5 overflow-y-auto p-3">
            {messages.length === 0 ? (
              <div className="space-y-2.5 pt-2">
                <p className="text-xs text-[#a69590]">
                  {t("overlay.chat_intro")}
                </p>
                <div className="grid gap-1.5">
                  {[
                    t("chat.q_upgrade"),
                    t("chat.q_resist"),
                    t("chat.q_support"),
                  ].map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => sendOverlayPrompt(q, false)}
                      className="rounded-md border border-[#331e20] bg-[#130a0b] px-2.5 py-2 text-left text-xs text-[#dfd3c8] transition hover:border-[#dfba78]/60 hover:bg-[#1a0e10]"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((m) => (
                <div
                  key={m.id}
                  className={`rounded-lg border px-3 py-2 text-xs ${
                    m.role === "user"
                      ? "ml-6 border-[#5c362a] bg-[#1d0f11] text-[#f5ece2]"
                      : "mr-2 border-[#2a1719] bg-[#110809] text-[#e6dfd7]"
                  }`}
                >
                  {m.role === "assistant" ? (
                    m.error ? (
                      <span className="text-rose-300">{m.error}</span>
                    ) : m.content ? (
                      <div className="prose prose-invert max-w-none text-xs leading-relaxed">
                        <MarkdownRenderer content={m.content} />
                      </div>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 text-[#a69590]">
                        <Loader2 className="h-3 w-3 animate-spin text-[#dfba78]" />
                        {t("overlay.thinking")}
                      </span>
                    )
                  ) : (
                    <span>{m.content}</span>
                  )}
                </div>
              ))
            )}
          </div>

          <div className="border-t border-[#2a1719] bg-[#100809] p-2.5">
            {comparison && (
              <label className="mb-1.5 flex cursor-pointer items-center gap-1.5 text-[11px] text-[#b9a59e]">
                <input
                  type="checkbox"
                  checked={attachCompared}
                  onChange={(e) => setAttachCompared(e.target.checked)}
                  className="accent-[#dfba78]"
                />
                <span className="truncate">
                  {t("overlay.attach")}{" "}
                  <strong className="text-[#dfba78]">
                    {locName(comparison.candidate.name || comparison.candidate.base_type || "")}
                  </strong>
                </span>
              </label>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                sendOverlayPrompt(chatInput);
              }}
              className="flex items-center gap-1.5"
            >
              <input
                type="text"
                value={chatInput}
                onChange={(e) => setChatInput(e.target.value)}
                placeholder={t("overlay.chat_placeholder")}
                className="min-w-0 flex-1 rounded-md border border-[#3a2224] bg-[#080405] px-2.5 py-2 text-xs text-[#efe6da] placeholder:text-[#705e59] focus:border-[#dfba78] focus:outline-none"
              />
              {isStreaming ? (
                <button
                  type="button"
                  onClick={() => {
                    if (turnIdRef.current) void stopChatTurn(turnIdRef.current);
                    abortRef.current?.abort();
                  }}
                  className="rounded-md border border-rose-500/50 bg-rose-600/20 p-2 text-rose-200 hover:bg-rose-600/30"
                  title={t("chat.stop")}
                >
                  <Square className="h-3.5 w-3.5" />
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={!chatInput.trim()}
                  className="rounded-md border border-[#c94648] bg-[#9e2a2b] p-2 text-[#fff8f0] hover:bg-[#b83335] disabled:opacity-45"
                  title={t("chat.send")}
                >
                  <Send className="h-3.5 w-3.5" />
                </button>
              )}
            </form>
          </div>
        </div>
      )}

      {/* TAB 3: BUILD, CLIENT.TXT LOG & OVERLAY HUD SETTINGS */}
      {drawerTab === "build" && (
        <div className="flex-1 space-y-3 overflow-y-auto p-3 text-xs">
          {/* Active Build Session + 1-click PoB2 Sync */}
          <div className="rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="font-serif text-xs font-semibold text-[#dfba78]">
                {t("overlay.active_build")}
              </span>
              <button
                type="button"
                disabled={isRefreshingPoB}
                onClick={handleRefreshPoB}
                className="inline-flex items-center gap-1 rounded border border-[#543427] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78] disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${isRefreshingPoB ? "animate-spin" : ""}`} />
                {t("nav.sync_pob")}
              </button>
            </div>

            {confirmRefreshPoB && (
              <div className="mb-2 rounded border border-amber-500/40 bg-amber-500/10 p-2 text-[11px] leading-snug text-amber-200">
                {t("local.refresh_confirm", { n: localChanges.length })}
                <div className="mt-1.5 flex gap-1.5">
                  <button
                    type="button"
                    onClick={runRefreshPoB}
                    className="rounded border border-amber-500/50 bg-amber-500/20 px-2 py-0.5 font-medium text-amber-100 hover:bg-amber-500/30"
                  >
                    {t("nav.sync_pob")}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmRefreshPoB(false)}
                    className="rounded border border-[#3a2224] bg-[#140a0b] px-2 py-0.5 text-[#d6c9bf] hover:text-[#efe6da]"
                  >
                    {t("common.cancel")}
                  </button>
                </div>
              </div>
            )}

            {state?.sessions && state.sessions.length > 0 ? (
              <select
                value={selectedSessionId}
                onChange={(e) => handleSessionChange(e.target.value)}
                className="w-full rounded border border-[#362022] bg-[#090506] px-2 py-1.5 text-xs text-[#efe6da] focus:border-[#dfba78] focus:outline-none"
              >
                {state.sessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.env_key === "general" ? t("nav.general") : s.env_title || s.title}
                  </option>
                ))}
              </select>
            ) : (
              <p className="text-[11px] text-[#9b8984]">
                {t("overlay.no_sessions", { sync: t("nav.sync_pob") })}
              </p>
            )}

            {state?.build?.keystones && state.build.keystones.length > 0 && (
              <div className="mt-2.5 flex flex-wrap gap-1">
                {state.build.keystones.map((k) => (
                  <span
                    key={k.name}
                    className="rounded border border-[#5c3d24] bg-[#1c130d] px-1.5 py-0.5 text-[10.5px] text-[#ecc681]"
                  >
                    {locName(k.name)}
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* Client.txt Live Tracker */}
          <div className="rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="flex items-center gap-1.5 font-serif text-xs font-semibold text-[#dfba78]">
                <MapPin className="h-3.5 w-3.5" />
                {t("overlay.log_title")}
              </span>
              <span
                className={`rounded-full px-2 py-0.5 font-mono text-[10px] ${
                  clientLog?.found
                    ? "bg-emerald-500/15 text-emerald-300"
                    : "bg-zinc-700/30 text-zinc-400"
                }`}
              >
                {t(clientLog?.found ? "overlay.connected" : "overlay.not_found")}
              </span>
            </div>

            {clientLog?.zone ? (
              <div className="mb-2 space-y-1 text-[11.5px]">
                <div className="flex items-center justify-between">
                  <span className="text-[#9e8a84]">{t("overlay.zone")}</span>
                  <span className="font-medium text-[#efe6da]">
                    {clientLog.zone}
                    {clientLog.area_level ? ` (${t("overlay.area_level", { n: clientLog.area_level })})` : ""}
                  </span>
                </div>
                {clientLog.character_level && (
                  <div className="flex items-center justify-between">
                    <span className="text-[#9e8a84]">{t("common.character")}</span>
                    <span className="font-medium text-[#dfba78]">
                      {clientLog.character_name} · {t("overlay.level", { n: clientLog.character_level })}
                    </span>
                  </div>
                )}
              </div>
            ) : (
              <p className="mb-2 text-[11px] text-[#9b8984]">
                {t("overlay.log_readonly")}
              </p>
            )}

            <div className="flex gap-1.5">
              <input
                type="text"
                value={customLogPath}
                onChange={(e) => setCustomLogPath(e.target.value)}
                placeholder="C:\...\Path of Exile 2\logs\Client.txt"
                className="min-w-0 flex-1 rounded border border-[#321d1f] bg-[#080405] px-2 py-1 font-mono text-[10.5px] text-[#dcd1c7] placeholder:text-[#665651] focus:border-[#dfba78] focus:outline-none"
              />
              <button
                type="button"
                onClick={() => updatePref({ client_txt_path: customLogPath })}
                className="shrink-0 rounded border border-[#4c2d23] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78]"
              >
                {t("common.set")}
              </button>
            </div>
          </div>

          {/* Overlay Behavior & Hotkeys */}
          <div className="space-y-2.5 rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="font-serif text-xs font-semibold text-[#dfba78]">
              {t("overlay.controls")}
            </div>

            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-[#d6c9bf]">{t("overlay.auto_compare")}</span>
              <input
                type="checkbox"
                checked={prefs.auto_compare_clipboard}
                onChange={(e) => updatePref({ auto_compare_clipboard: e.target.checked })}
                className="accent-[#dfba78]"
              />
            </label>

            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-[#d6c9bf]">{t("overlay.auto_hide")}</span>
              <input
                type="checkbox"
                checked={prefs.auto_hide_outside_poe2}
                onChange={(e) => updatePref({ auto_hide_outside_poe2: e.target.checked })}
                className="accent-[#dfba78]"
              />
            </label>

            <div>
              <div className="mb-1 flex items-center justify-between text-[11px] text-[#b4a19b]">
                <span>{t("overlay.opacity")}</span>
                <span className="font-mono text-[#dfba78]">
                  {Math.round(prefs.opacity * 100)}%
                </span>
              </div>
              <input
                type="range"
                min={0.4}
                max={1}
                step={0.02}
                value={prefs.opacity}
                onChange={(e) => handleOpacityChange(parseFloat(e.target.value))}
                className="w-full cursor-pointer accent-[#dfba78]"
              />
            </div>

            {isNative && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-[#d6c9bf]">{t("overlay.drawer_key")}</span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={isCapturingKey ? stopKeyCapture : startKeyCapture}
                    title={t("overlay.key_tip")}
                    className={`min-w-[84px] rounded border px-2 py-1 font-mono text-[11px] font-semibold transition ${
                      isCapturingKey
                        ? "animate-pulse border-[#dfba78] bg-[#2a1a12] text-[#fff7ef]"
                        : "border-[#4c2d23] bg-[#1a0e10] text-[#dfba78] hover:border-[#dfba78]"
                    }`}
                  >
                    {isCapturingKey ? t("overlay.press_key") : drawerKey}
                  </button>
                  {drawerKey !== '"' && !isCapturingKey && (
                    <button
                      type="button"
                      onClick={resetDrawerKey}
                      title={`${t("common.reset")} (")`}
                      className="rounded border border-[#382123] px-1.5 py-1 text-[10.5px] text-[#8f7a74] hover:border-[#dfba78] hover:text-[#dfba78]"
                    >
                      {t("common.reset")}
                    </button>
                  )}
                </div>
              </div>
            )}

            <div className="grid grid-cols-2 gap-1.5 pt-1 font-mono text-[10.5px] text-[#b29e98]">
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">{drawerKey}</strong> {t("overlay.toggle_drawer")}
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">Ctrl+C</strong> {t("overlay.auto_compare_short")}
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">Esc</strong> {t("overlay.mini_hud")}
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">×</strong> {t("overlay.quit")}
              </div>
            </div>

            {isNative && (
              <div className="flex gap-1.5 pt-1">
                <button
                  type="button"
                  onClick={() => updatePref({ click_through: true })}
                  className="flex flex-1 items-center justify-center gap-1 rounded border border-[#4c2d23] bg-[#190e10] py-1.5 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78]"
                >
                  <Lock className="h-3 w-3" />
                  {t("overlay.lock_mini")}
                </button>
                <button
                  type="button"
                  onClick={() => getBridge()?.close_overlay?.()}
                  className="flex items-center justify-center gap-1 rounded border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25"
                >
                  {prefs.auto_hide_outside_poe2 ? (
                    <EyeOff className="h-3 w-3" />
                  ) : (
                    <Eye className="h-3 w-3" />
                  )}
                  {t("overlay.quit")}
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Footer */}
      <div className="flex items-center justify-between gap-2 border-t border-[#2e1a1c] bg-[#100809] px-3 py-2">
        <span className="truncate font-mono text-[10px] text-[#8a7671]">
          {drawerKey} {t("overlay.drawer")} · Ctrl+C {t("overlay.tab_compare")} · Esc {t("overlay.mini_hud")}
        </span>
        <button
          type="button"
          onClick={() => {
            const bridge = getBridge();
            if (bridge?.open_support_url) {
              void bridge.open_support_url();
            } else {
              window.open(SUPPORT_URL, "_blank", "noopener,noreferrer");
            }
          }}
          title={t("common.support_app")}
          className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-[#b58a42]/80 bg-gradient-to-b from-[#24170c] to-[#150d07] px-3 py-1 text-xs font-semibold text-[#f2d291] shadow-[0_0_12px_rgba(223,186,120,0.12)] transition hover:border-[#ebd094] hover:text-[#fff0c9]"
        >
          <Heart className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
          <span>{t("common.support")}</span>
        </button>
      </div>
    </div>
  );
}
