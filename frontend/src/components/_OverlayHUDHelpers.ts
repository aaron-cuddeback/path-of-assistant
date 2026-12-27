"use client";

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
  clearOverlayComparison,
  comparisonElement,
  getOverlayState,
} from "@/lib/api";
import { type DrawerHotkey } from "@/lib/hotkey";
import { errorText, translate } from "@/lib/translate";
import { isRecord } from "./MobalyticsPanel";

export type OverlayMode = "mini" | "compare" | "drawer";
export type DrawerTab = "compare" | "chat" | "build";

export interface OverlayChatMsg {
  id: string;
  role: "user" | "assistant";
  content: string;
  isStreaming?: boolean;
  error?: string;
}

export interface HotkeyResult {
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
  pause_hotkey?: (paused: boolean) => Promise<unknown>;
  hide_overlay?: () => Promise<unknown>;
  close_overlay?: () => Promise<unknown>;
}

export interface ItemComparedPayload {
  comparison: OverlayComparisonResult;
  raw_text?: string;
  update?: boolean;
}

export const DEFAULT_PREFS: OverlayPreferences = {
  auto_compare_clipboard: true,
  auto_hide_outside_poe2: false,
  opacity: 0.94,
  click_through: false,
};

export const NAV_TAB_BY_COMMAND: Record<string, DrawerTab> = {
  open_compare: "compare",
  open_chat: "chat",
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

export function isOverlayMode(val: unknown): val is OverlayMode {
  return val === "mini" || val === "compare" || val === "drawer";
}

function hasHotkeyNumbers(rec: Record<string, unknown>): boolean {
  return typeof rec.vk === "number" && typeof rec.mods === "number";
}

export function isDrawerHotkey(val: unknown): val is DrawerHotkey {
  if (!isRecord(val)) return false;
  return hasHotkeyNumbers(val) && typeof val.label === "string";
}

export async function fetchOverlayStateSafe(sessionId?: string | null): Promise<OverlayStateResponse | null> {
  try {
    return await getOverlayState(sessionId);
  } catch {
    return null;
  }
}

export async function clearComparisonSafe(): Promise<boolean> {
  try {
    await clearOverlayComparison();
    return true;
  } catch {
    return false;
  }
}

export async function readBrowserClipboardSafe(): Promise<string | null> {
  try {
    return await navigator.clipboard.readText();
  } catch {
    return null;
  }
}

export function buildChatContextPayload(build: OverlayBuildSummary | null | undefined): Record<string, unknown> | null {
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

export function formatHotkeyResultMessage(res: HotkeyResult): string {
  if (res.ok) return translate("overlay.key_set", { key: res.hotkey.label });
  return errorText("err.key", res.reason);
}

export function applyHotkeyResultIfPresent(
  res: HotkeyResult | undefined,
  onLabel: (label: string) => void,
  flashNotice: (msg: string) => void
): void {
  if (!res) return;
  if (res.hotkey?.label) onLabel(res.hotkey.label);
  flashNotice(formatHotkeyResultMessage(res));
}

export function mergePreferencePatch(prev: OverlayPreferences, patch: Partial<OverlayPreferences>): OverlayPreferences {
  return {
    auto_compare_clipboard: pickDefined(patch.auto_compare_clipboard, prev.auto_compare_clipboard),
    auto_hide_outside_poe2: pickDefined(patch.auto_hide_outside_poe2, prev.auto_hide_outside_poe2),
    opacity: pickDefined(patch.opacity, prev.opacity),
    click_through: pickDefined(patch.click_through, prev.click_through),
  };
}

export function resolvePendingTimeoutSeconds(comparison: OverlayComparisonResult | null): number {
  if (!comparison?.character_pending) return 0;
  return comparison.character_pending_timeout_s ?? 195;
}

export function shouldCollapseToMiniOnKey(
  key: string,
  ctx: { isNative: boolean; mode: OverlayMode; isCapturingKey: boolean }
): boolean {
  if (key !== "Escape" || !ctx.isNative) return false;
  return ctx.mode !== "mini" && !ctx.isCapturingKey;
}

export function applyStreamEventToMessage(msg: OverlayChatMsg, ev: StreamEvent): OverlayChatMsg {
  if (ev.type === "token") return { ...msg, content: msg.content + ev.text };
  if (ev.type === "error") return { ...msg, error: errorText("err.chat", ev.message), isStreaming: false };
  if (ev.type === "done") return { ...msg, isStreaming: false };
  return msg;
}

export function updateMessageById(
  messages: OverlayChatMsg[],
  targetId: string,
  updater: (msg: OverlayChatMsg) => OverlayChatMsg
): OverlayChatMsg[] {
  return messages.map((m) => (m.id === targetId ? updater(m) : m));
}

export function collectAttachedComparison(
  includeCompared: boolean,
  comparison: OverlayComparisonResult | null
): AttachedBuildElement[] | undefined {
  if (!includeCompared || !comparison) return undefined;
  return [comparisonElement(comparison)];
}

export function nonEmptyOrUndefined(val: string | null | undefined): string | undefined {
  return val ? val : undefined;
}

export function nonEmptyOrNull(val: string | null | undefined): string | null {
  return val ? val : null;
}

export function detectNativeOverlayFlag(): boolean {
  if (typeof window === "undefined") return false;
  const params = new URLSearchParams(window.location.search);
  return params.get("native") === "1" || Boolean(window.pywebview?.api);
}

export function isOverlayPreferencePayload(val: unknown): val is OverlayPreferences {
  return isRecord(val) && typeof val.opacity === "number";
}

export function isClientLogPayload(val: unknown): val is ClientLogState {
  return isRecord(val) && typeof val.found === "boolean";
}

export function isItemComparedPayload(val: unknown): val is ItemComparedPayload {
  return isRecord(val) && isRecord(val.comparison);
}

export function isMissingSessionError(err: unknown): boolean {
  return err instanceof Error && /session does not exist/i.test(err.message);
}

function hasMatchedSessionSlot(
  cmp: OverlayComparisonResult | null
): cmp is OverlayComparisonResult & { matched_slot: string; session_id: string } {
  if (!cmp) return false;
  return Boolean(cmp.matched_slot && cmp.session_id);
}

export function canEquipReadyPayload(
  cmp: OverlayComparisonResult | null,
  raw: string,
  busy: boolean
): cmp is OverlayComparisonResult & { matched_slot: string; session_id: string } {
  if (busy || !raw) return false;
  return hasMatchedSessionSlot(cmp);
}

export function formatSyncPoBNotice(replacedCount: number | undefined): string {
  if (replacedCount) return translate("overlay.synced_replaced", { n: replacedCount });
  return translate("overlay.synced");
}

export function createOverlayChatSessionSpec(current: OverlayStateResponse["active_session"] | undefined) {
  const envKey = current?.env_key ? current.env_key : "general";
  const envTitle = current?.env_title ? current.env_title : "General";
  const title = envKey === "general" ? "New Build Session" : `${current?.env_title} — New Chat`;
  return { title, envKey, envTitle };
}

export function isFreshUnusedSession(msgCount: number, freshId: string, selectedId: string): boolean {
  if (msgCount > 0 || !freshId) return false;
  return freshId === selectedId;
}

export function formatLogStatusKey(found: boolean): "overlay.log_connected" | "overlay.log_missing" {
  return found ? "overlay.log_connected" : "overlay.log_missing";
}

export function chooseInitialLogPath(prev: string, serverLogPath: string): string {
  if (prev) return prev;
  return serverLogPath ? serverLogPath : "";
}

export function collectOverlayNamesToLocalize(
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
