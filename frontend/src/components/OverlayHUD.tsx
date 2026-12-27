"use client";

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
import { DrawerHotkey } from "@/lib/hotkey";
import { SUPPORT_URL } from "@/lib/settings";
import ComparisonCard from "./ComparisonCard";
import MarkdownRenderer from "./MarkdownRenderer";
import { ClientLogPathInputRow, OpacityRangeInput } from "./OverlaySettingsPanel";
import { fmtCompact, pickDefined, swallowBridge, useOverlayFullViewModel } from "./_OverlayHUDController";

type OverlayMode = "mini" | "compare" | "drawer";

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

type HudView = ReturnType<typeof useOverlayFullViewModel>;

const RES_NAMES: Record<string, string> = { F: "Fire", C: "Cold", L: "Lightning" };

export default function OverlayHUD() {
  const v = useOverlayFullViewModel();
  if (v.mode === "mini") return renderMiniHud(v);
  if (v.mode === "compare") return renderComparePopup(v);
  return renderDrawerHud(v);
}

  const renderResBadge = (ts: HudView["ts"], label: string, val: number | null | undefined, color: string) => {
    if (val === null || val === undefined) return null;
    const low = label !== "Ch" && val < 75;
    return (
      <span
        className={`inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
          low
            ? "border border-rose-500/50 bg-rose-500/20 text-rose-200"
            : "border border-[#2e1b1d] bg-[#140b0c] " + color
        }`}
        title={`${ts(`${RES_NAMES[label] ?? "Chaos"} res`)}: ${val}%`}
      >
        <span className="opacity-70">{label}</span>
        <span>{val}%</span>
      </span>
    );
  };

  // Items equipped from the overlay or the chat since the last PoB2 import, with the undo control
  const renderLocalChanges = (v: HudView) => {
    const { localChanges, ts, locName, itemWas, showLocalChanges, setShowLocalChanges, isUndoingLocal, handleUndoLocalChanges, localChangesError, t } = v;
    if (localChanges.length === 0) return null;
    const summary = localChanges
      .map((c) => `${ts(c.slot_label)}: ${locName(c.item)}${c.replaced ? ` (${itemWas(c.replaced)})` : ""}`)
      .join("\n");
    return (
      <div className="border-b border-[#4a3720] bg-[#17100a] px-3 py-1.5 text-[11px]" data-local-changes={localChanges.length}>
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setShowLocalChanges((prev) => !prev)}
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
  function renderMiniHud(v: HudView) {
    const { prefs, clientLog, pobOff, t } = v;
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
        {MiniControls(v)}
      </div>
    );
  }

  function MiniControls({ prefs, drawerKey, handleClipboardButton, setMode, updatePref, isNative, t }: HudView) {
    return (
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
                  onClick={() => swallowBridge(getBridge()?.close_overlay?.())}
                  title={t("overlay.quit")}
                  className="rounded p-0.5 text-[#998680] hover:text-rose-300"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </>
          )}
        </div>
    );
  }

  // =========================================================================
  // SHARED COMPARISON CARD COMPONENT (used in both Compare Popup & Drawer)
  // =========================================================================
  const renderComparisonCard = (v: HudView) => {
    const { comparison, comparisonRaw, pendingTimedOut, isEquipping, equipError, handleClipboardButton, handleManualCompare, handleClearComparison, handleEquipped, askAIAboutComparedItem, t } = v;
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
  function renderComparePopup(v: HudView) {
    const { setDrawerTab, setMode, drawerKey, isNative, t } = v;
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
                onClick={() => swallowBridge(getBridge()?.close_overlay?.())}
                title={t("overlay.quit")}
                className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>

        {renderLocalChanges(v)}
        <div className="flex-1 overflow-y-auto p-3">{renderComparisonCard(v)}</div>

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
  function renderDrawerHud(v: HudView) {
    const { isNative, drawerTab } = v;
    return (
    <div
      className={`flex flex-col overflow-hidden bg-[#0b0607]/95 text-[#efe6da] backdrop-blur-md ${
        isNative
          ? "h-screen w-screen rounded-xl border border-[#5c392a] shadow-2xl"
          : "mx-auto my-4 h-[min(760px,calc(100vh-32px))] w-[min(490px,calc(100vw-24px))] rounded-xl border border-[#5c392a] shadow-2xl"
      }`}
    >
      {/* Header */}
      {DrawerHeader(v)}
      {/* Live PoB2 Stat Strip */}
      {DrawerStatStrip(v)}
      {renderLocalChanges(v)}
      {/* Navigation Tabs */}
      {DrawerTabsAndNotice(v)}
      {drawerTab === "compare" ? CompareTab(v) : drawerTab === "chat" ? ChatTab(v) : BuildTab(v)}
      {/* Footer */}
      {DrawerFooter(v)}
    </div>
    );
  }

  function DrawerHeader({ clientLog, setMode, isNative, t }: HudView) {
    return (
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
              onClick={() => swallowBridge(getBridge()?.close_overlay?.())}
              title={t("overlay.quit")}
              className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>
    );
  }

  function DrawerStatStrip({ pobOff, pobDef, pobRes, t, ts }: HudView) {
    return (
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
          {renderResBadge(ts, "F", pobRes?.fire, "text-[#f28c6b]")}
          {renderResBadge(ts, "C", pobRes?.cold, "text-[#7cc7f7]")}
          {renderResBadge(ts, "L", pobRes?.lightning, "text-[#f5db73]")}
          {renderResBadge(ts, "Ch", pobRes?.chaos, "text-[#d8b4fe]")}
        </div>
      </div>
    );
  }

  function DrawerTabsAndNotice({ drawerTab, setDrawerTab, statusNotice, t }: HudView) {
    return (
      <>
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
      </>
    );
  }

  // TAB 1: ITEM COMPARE
  function CompareTab(v: HudView) {
    const { compareError, manualPaste, setManualPaste, handleClipboardButton, handleManualCompare, isComparing, t } = v;
    return (
        <div className="flex-1 space-y-3 overflow-y-auto p-3">
          {renderComparisonCard(v)}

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
    );
  }

  // TAB 2: QUICK AI CHAT
  function ChatTab(v: HudView) {
    const { state, isStreaming, isStartingChat, handleNewChat, t } = v;
    return (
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
          {ChatMessagesFeed(v)}
          {ChatInputFooter(v)}
        </div>
    );
  }

  function ChatAssistantBody({ m, t }: { m: OverlayChatMsg; t: HudView["t"] }) {
    if (m.error) return <span className="text-rose-300">{m.error}</span>;
    if (m.content) {
      return (
        <div className="prose prose-invert max-w-none text-xs leading-relaxed">
          <MarkdownRenderer content={m.content} />
        </div>
      );
    }
    return (
      <span className="inline-flex items-center gap-1.5 text-[#a69590]">
        <Loader2 className="h-3 w-3 animate-spin text-[#dfba78]" />
        {t("overlay.thinking")}
      </span>
    );
  }

  function ChatMessagesFeed({ chatScrollRef, messages, sendOverlayPrompt, t }: HudView) {
    return (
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
                  {m.role === "assistant" ? <ChatAssistantBody m={m} t={t} /> : <span>{m.content}</span>}
                </div>
              ))
            )}
          </div>
    );
  }

  function ChatInputFooter({ comparison, attachCompared, setAttachCompared, locName, chatInput, setChatInput, sendOverlayPrompt, isStreaming, stopStream, t }: HudView) {
    return (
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
                    {locName(pickDefined(comparison.candidate.name, comparison.candidate.base_type ?? ""))}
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
                  onClick={stopStream}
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
    );
  }

  // TAB 3: BUILD, CLIENT.TXT LOG & OVERLAY HUD SETTINGS
  function BuildTab(v: HudView) {
    return (
        <div className="flex-1 space-y-3 overflow-y-auto p-3 text-xs">
          {/* Active Build Session + 1-click PoB2 Sync */}
          {BuildActiveCard(v)}

          {/* Client.txt Live Tracker */}
          {ClientLogCard(v)}

          {/* Overlay Behavior & Hotkeys */}
          {ControlsCard(v)}
        </div>
    );
  }

  function BuildActiveCard(v: HudView) {
    const { isRefreshingPoB, handleRefreshPoB, confirmRefreshPoB, localChanges, runRefreshPoB, setConfirmRefreshPoB, state, selectedSessionId, handleSessionChange, t } = v;
    return (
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

            {BuildKeystonesRow(v)}
          </div>
    );
  }

  function BuildKeystonesRow({ state, locName }: HudView) {
    return (
      <>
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
      </>
    );
  }

  function ClientLogCard({ clientLog, customLogPath, setCustomLogPath, updatePref, t }: HudView) {
    return (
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

            <ClientLogPathInputRow
              value={customLogPath}
              onChange={setCustomLogPath}
              onSave={() => updatePref({ client_txt_path: customLogPath })}
              buttonClassName="shrink-0 rounded border border-[#4c2d23] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78]"
            />
          </div>
    );
  }

  function ControlsCard(v: HudView) {
    const { prefs, updatePref, handleOpacityChange, isNative, isCapturingKey, stopKeyCapture, startKeyCapture, drawerKey, resetDrawerKey, t } = v;
    return (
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
              <OpacityRangeInput opacity={prefs.opacity} onChange={handleOpacityChange} />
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

            {NativeQuitRow(v)}
          </div>
    );
  }

  function NativeQuitRow({ isNative, updatePref, prefs, t }: HudView) {
    if (!isNative) return null;
    return (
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
                  onClick={() => swallowBridge(getBridge()?.close_overlay?.())}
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
    );
  }

  function DrawerFooter({ drawerKey, t }: HudView) {
    return (
      <div className="flex items-center justify-between gap-2 border-t border-[#2e1a1c] bg-[#100809] px-3 py-2">
        <span className="truncate font-mono text-[10px] text-[#8a7671]">
          {drawerKey} {t("overlay.drawer")} · Ctrl+C {t("overlay.tab_compare")} · Esc {t("overlay.mini_hud")}
        </span>
        <button
          type="button"
          onClick={() => {
            const bridge = getBridge();
            if (bridge?.open_support_url) {
              swallowBridge(bridge.open_support_url());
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
    );
  }
