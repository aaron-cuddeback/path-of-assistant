"use client";

import React, {
  type DragEvent,
  type FormEvent,
  type ReactNode,
  type RefObject,
  type WheelEvent as ReactWheelEvent,
} from "react";
import {
  BookOpen,
  BookmarkCheck,
  ClipboardPaste,
  ExternalLink,
  Heart,
  Layers,
  Link2,
  Loader2,
  Maximize2,
  Minimize2,
  Network,
  PanelLeft,
  Plus,
  RefreshCw,
  Settings,
  Shield,
  Sparkles,
  Swords,
} from "lucide-react";
import {
  type AttachedBuildElement,
  type MobalyticsBuild,
  type OverlayComparisonResult,
  type OverlayLocalChangeResponse,
  type ParsedPoEItem,
  type PassivePlan,
  type SourceCitation,
  openTradeLink,
} from "@/lib/api";
import type { useI18n } from "@/lib/i18n";
import type { PassiveNodeHighlight, PassiveNodeLookup } from "@/lib/passiveTreeLookup";
import { SUPPORT_URL } from "@/lib/settings";
import ChatItemComparison from "./ChatItemComparison";
import MarkdownRenderer from "./MarkdownRenderer";
import { PassivePlanSummary } from "./PassiveRespecPanel";
import ChatInterfaceComposer, {
  type ChatInterfaceComposerProps,
  type ComposerHandle,
} from "./_ChatInterfaceComposer";
import {
  type TranslateFn,
  type UIMessage,
  domainBadgeClass,
  formatPastedItemStatBadge,
  rarityTheme,
  shownTitle,
} from "./_ChatInterfaceHelpers";

type ServerTextFn = ReturnType<typeof useI18n>["ts"];
type UpdateBadgeState = "update" | "restart" | null;

export interface ChatInterfacePaneProps {
  buildStageOpen: boolean;
  chatWidth: number;
  isWideChat: boolean;
  isDragOver: boolean;
  activeEnvKey: string;
  activeEnvTitle: string;
  zoneChip: ReactNode;
  mobaUrl: string;
  mobaLoading: boolean;
  mobaError: string | null;
  overlayLaunching: boolean;
  overlayStatus: string | null;
  loadedBuild: MobalyticsBuild | null;
  memSummary: string;
  updateBadge: UpdateBadgeState;
  messagesContainerRef: RefObject<HTMLDivElement | null>;
  bottomRef: RefObject<HTMLDivElement | null>;
  composerRef: RefObject<ComposerHandle | null>;
  totalMessages: number;
  visibleCount: number;
  visibleMessages: UIMessage[];
  isStreaming: boolean;
  passiveLookup: PassiveNodeLookup | null;
  allocatedNodeIdSet: Set<string>;
  allocatedDistances: Map<string, number> | undefined;
  pinnedPassive: PassiveNodeHighlight | null;
  isTreeTabOpen: boolean;
  composer: ChatInterfaceComposerProps;
  onDragOver: (e: DragEvent) => void;
  onDragLeave: () => void;
  onDrop: (e: DragEvent) => void;
  onToggleSidebar: () => void;
  onMobaUrlChange: (value: string) => void;
  onLoadMobalytics: (e?: FormEvent) => void;
  onSyncLocalPoB: () => void;
  onLaunchOverlay: () => void;
  onOpenBuildStage: () => void;
  onOpenTreeTab: () => void;
  onOpenMemory: () => void;
  onOpenSettings: () => void;
  onToggleChatWidth: () => void;
  onMessagesScroll: () => void;
  onMessagesWheel: (e: ReactWheelEvent<HTMLDivElement>) => void;
  onOpenItemModal: () => void;
  onSendMessage: (textOverride?: string) => void;
  onOpenLightbox: (dataUrl: string) => void;
  onItemEquipped: (res: OverlayLocalChangeResponse) => void;
  onAskAboutItem: (comparison: OverlayComparisonResult) => void;
  onHoverPassiveNode: (hl: PassiveNodeHighlight | null) => void;
  onClickPassiveNode: (hl: PassiveNodeHighlight) => void;
  onShowPlanOnTree: (plan: PassivePlan) => void;
  onNewSessionInEnv: (envKey: string, envTitle: string) => void;
  shownSubtitle: (subtitle: string) => string;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}

function settingsTitle(updateBadge: UpdateBadgeState, t: TranslateFn): string {
  if (updateBadge === "update") return t("nav.update_available_tip");
  if (updateBadge === "restart") return t("nav.update_restart_tip");
  return t("nav.settings_tip");
}

function asideWidthClass(buildStageOpen: boolean, isDragOver: boolean): string {
  const size = buildStageOpen ? "shrink-0" : "min-w-0 flex-1";
  const drag = isDragOver ? "ring-2 ring-inset ring-[#e2b66d] bg-[#140a0c]" : "";
  return `flex flex-col bg-[#090607]/95 transition-colors ${size} ${drag}`;
}

function HeaderBrandGroup({
  buildStageOpen,
  activeEnvTitle,
  zoneChip,
  onToggleSidebar,
  t,
}: {
  buildStageOpen: boolean;
  activeEnvTitle: string;
  zoneChip: ReactNode;
  onToggleSidebar: () => void;
  t: TranslateFn;
}) {
  const heading = buildStageOpen ? t("nav.assistant") : "Path of Assistant";
  return (
    <div className="flex min-w-0 items-center gap-2">
      {!buildStageOpen && (
        <>
          <button
            onClick={onToggleSidebar}
            className="rounded border border-[#3a1e20] bg-[#130a0b] p-1.5 text-[#d1c5be] transition hover:border-[#7a2a2e]"
            title={t("nav.toggle_sidebar")}
          >
            <PanelLeft className="h-4 w-4" />
          </button>
          <img
            src="/logo.png"
            alt="Path of Assistant"
            className="h-7 w-7 rounded-sm border border-[#7a5828]/80 object-cover"
          />
        </>
      )}
      <span className="font-display text-sm font-semibold tracking-wide text-[#f3e9dc]">
        {heading}
      </span>
      <span className="truncate rounded border border-[#2c1719] bg-[#140b0c] px-2 py-0.5 text-[11px] text-[#9c8985]">
        {shownTitle(activeEnvTitle, t)}
      </span>
      {!buildStageOpen && zoneChip}
    </div>
  );
}

function InlineImportForm({
  mobaUrl,
  mobaLoading,
  onMobaUrlChange,
  onLoadMobalytics,
  t,
}: {
  mobaUrl: string;
  mobaLoading: boolean;
  onMobaUrlChange: (value: string) => void;
  onLoadMobalytics: (e?: FormEvent) => void;
  t: TranslateFn;
}) {
  const submitDisabled = mobaLoading || !mobaUrl.trim();
  const content = mobaLoading ? (
    <Loader2 className="h-3.5 w-3.5 animate-spin" />
  ) : (
    t("nav.import_build")
  );

  return (
    <form
      onSubmit={onLoadMobalytics}
      className="flex min-w-[220px] max-w-md flex-1 items-center gap-1.5"
    >
      <div className="relative flex-1">
        <Link2 className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#806866]" />
        <input
          value={mobaUrl}
          onChange={(e) => onMobaUrlChange(e.target.value)}
          placeholder={t("nav.import_placeholder")}
          className="w-full rounded border border-[#3a1e20] bg-[#0e0809] py-1.5 pl-8 pr-2.5 text-xs text-[#f3e9dc] placeholder:text-[#6e5a57] focus:border-[#9a2c2c] focus:outline-none"
        />
      </div>
      <button
        type="submit"
        disabled={submitDisabled}
        className="inline-flex shrink-0 items-center gap-1 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-2.5 py-1.5 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-40"
      >
        {content}
      </button>
    </form>
  );
}

interface CollapsedHeaderActionsProps {
  mobaLoading: boolean;
  overlayLaunching: boolean;
  overlayStatus: string | null;
  loadedBuild: MobalyticsBuild | null;
  memSummary: string;
  updateBadge: UpdateBadgeState;
  onSyncLocalPoB: () => void;
  onLaunchOverlay: () => void;
  onOpenBuildStage: () => void;
  onOpenMemory: () => void;
  onOpenSettings: () => void;
  t: TranslateFn;
}

function OverlayButtonLabel({
  overlayLaunching,
  overlayStatus,
  t,
}: {
  overlayLaunching: boolean;
  overlayStatus: string | null;
  t: TranslateFn;
}) {
  const icon = overlayLaunching ? (
    <Loader2 className="h-3.5 w-3.5 animate-spin text-[#dfba78]" />
  ) : (
    <Layers className="h-3.5 w-3.5 text-[#dfba78]" />
  );
  return (
    <>
      {icon}
      <span className="hidden sm:inline">{overlayStatus || t("nav.overlay")}</span>
    </>
  );
}

function MemoryNavButton({
  memSummary,
  onOpenMemory,
  t,
}: {
  memSummary: string;
  onOpenMemory: () => void;
  t: TranslateFn;
}) {
  const tip = memSummary ? t("memory.tip", { text: memSummary }) : t("nav.build_memory");
  const suffix = memSummary ? `: ${memSummary}` : "";
  return (
    <button
      onClick={onOpenMemory}
      className="inline-flex items-center gap-1 rounded border border-[#5c4527]/70 bg-[#18110a] px-2 py-1 text-xs font-medium text-[#dfba78] transition hover:border-[#c89b54]"
      title={tip}
    >
      <BookmarkCheck className="h-3.5 w-3.5" />
      <span className="hidden lg:inline">
        {t("nav.memory")}
        {suffix}
      </span>
    </button>
  );
}

function SyncAndOverlayButtons(props: CollapsedHeaderActionsProps) {
  const { mobaLoading, overlayLaunching, t } = props;
  const spinClass = mobaLoading ? "animate-spin" : "";
  return (
    <>
      <button
        onClick={props.onSyncLocalPoB}
        disabled={mobaLoading}
        className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78] disabled:opacity-50"
        title={t("nav.sync_tip")}
      >
        <RefreshCw className={`h-3.5 w-3.5 text-[#dfba78] ${spinClass}`} />
        <span className="hidden sm:inline">{t("nav.sync_pob")}</span>
      </button>
      <button
        onClick={props.onLaunchOverlay}
        disabled={overlayLaunching}
        className="inline-flex items-center gap-1 rounded border border-[#6e3a2b] bg-[#1f1011] px-2.5 py-1 text-xs font-medium text-[#f6d99a] transition hover:border-[#dfba78] disabled:opacity-50"
        title={t("nav.overlay_tip")}
      >
        <OverlayButtonLabel
          overlayLaunching={overlayLaunching}
          overlayStatus={props.overlayStatus}
          t={t}
        />
      </button>
    </>
  );
}

function SettingsNavButton({
  updateBadge,
  onOpenSettings,
  t,
}: {
  updateBadge: UpdateBadgeState;
  onOpenSettings: () => void;
  t: TranslateFn;
}) {
  return (
    <button
      onClick={onOpenSettings}
      className="relative inline-flex items-center gap-1 rounded border border-[#3a1e20] bg-[#130a0b] px-2 py-1 text-xs text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#f3e9dc]"
      title={settingsTitle(updateBadge, t)}
      aria-label={t("nav.settings")}
    >
      <Settings className="h-3.5 w-3.5" />
      {updateBadge && (
        <span className="h-2 w-2 rounded-full bg-[#e8c682] shadow-[0_0_8px_#e8c682]" />
      )}
    </button>
  );
}

function CollapsedHeaderActions(props: CollapsedHeaderActionsProps) {
  const { loadedBuild, t } = props;
  const buildLabel = t(loadedBuild ? "nav.show_build" : "nav.build_panel");

  return (
    <>
      <SyncAndOverlayButtons {...props} />
      <button
        onClick={props.onOpenBuildStage}
        className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78]"
        title={t("nav.build_panel_tip")}
      >
        <Swords className="h-3.5 w-3.5 text-[#dfba78]" />
        <span className="hidden sm:inline">{buildLabel}</span>
      </button>
      <MemoryNavButton
        memSummary={props.memSummary}
        onOpenMemory={props.onOpenMemory}
        t={t}
      />
      <a
        href={SUPPORT_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-[#b58a42]/80 bg-gradient-to-b from-[#24170c] to-[#150d07] px-3 py-1 text-xs font-semibold text-[#f2d291] transition hover:border-[#ebd094] hover:text-[#fff0c9]"
        title={t("common.support_app")}
      >
        <Heart className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
        <span>{t("common.support")}</span>
      </a>
      <SettingsNavButton
        updateBadge={props.updateBadge}
        onOpenSettings={props.onOpenSettings}
        t={t}
      />
    </>
  );
}

function ExpandChatButton({
  isWideChat,
  onToggleChatWidth,
  t,
}: {
  isWideChat: boolean;
  onToggleChatWidth: () => void;
  t: TranslateFn;
}) {
  const icon = isWideChat ? (
    <Minimize2 className="h-3.5 w-3.5" />
  ) : (
    <Maximize2 className="h-3.5 w-3.5" />
  );
  return (
    <button
      onClick={onToggleChatWidth}
      className="rounded border border-[#3a1e20] bg-[#130a0b] p-1 text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#dfba78]"
      title={t(isWideChat ? "nav.chat_collapse" : "nav.chat_expand")}
    >
      {icon}
    </button>
  );
}

function HeaderRightControls(props: ChatInterfacePaneProps) {
  if (props.buildStageOpen) {
    return (
      <div className="flex shrink-0 items-center gap-1.5">
        <ExpandChatButton
          isWideChat={props.isWideChat}
          onToggleChatWidth={props.onToggleChatWidth}
          t={props.t}
        />
      </div>
    );
  }
  return (
    <div className="flex shrink-0 items-center gap-1.5">
      <CollapsedHeaderActions
        mobaLoading={props.mobaLoading}
        overlayLaunching={props.overlayLaunching}
        overlayStatus={props.overlayStatus}
        loadedBuild={props.loadedBuild}
        memSummary={props.memSummary}
        updateBadge={props.updateBadge}
        onSyncLocalPoB={props.onSyncLocalPoB}
        onLaunchOverlay={props.onLaunchOverlay}
        onOpenBuildStage={props.onOpenBuildStage}
        onOpenMemory={props.onOpenMemory}
        onOpenSettings={props.onOpenSettings}
        t={props.t}
      />
    </div>
  );
}

function MobaErrorBanner({
  buildStageOpen,
  mobaError,
}: {
  buildStageOpen: boolean;
  mobaError: string | null;
}) {
  if (buildStageOpen || !mobaError) return null;
  return (
    <div className="mt-2 rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 py-1.5 text-xs text-[#f2a7a7]">
      {mobaError}
    </div>
  );
}

function ChatPaneHeader(props: ChatInterfacePaneProps) {
  return (
    <div className="border-b border-[#2a1618] px-4 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <HeaderBrandGroup
          buildStageOpen={props.buildStageOpen}
          activeEnvTitle={props.activeEnvTitle}
          zoneChip={props.zoneChip}
          onToggleSidebar={props.onToggleSidebar}
          t={props.t}
        />
        {!props.buildStageOpen && (
          <InlineImportForm
            mobaUrl={props.mobaUrl}
            mobaLoading={props.mobaLoading}
            onMobaUrlChange={props.onMobaUrlChange}
            onLoadMobalytics={props.onLoadMobalytics}
            t={props.t}
          />
        )}
        <HeaderRightControls {...props} />
      </div>
      <MobaErrorBanner buildStageOpen={props.buildStageOpen} mobaError={props.mobaError} />
    </div>
  );
}

interface WelcomeViewProps {
  loadedBuild: MobalyticsBuild | null;
  mobaLoading: boolean;
  onSyncLocalPoB: () => void;
  onOpenItemModal: () => void;
  onOpenTreeTab: () => void;
  onSendMessage: (textOverride?: string) => void;
  locName: (name: string) => string;
  t: TranslateFn;
}

function WelcomeQuickQuestions({
  loadedBuild,
  onSendMessage,
  t,
}: {
  loadedBuild: MobalyticsBuild | null;
  onSendMessage: (textOverride?: string) => void;
  t: TranslateFn;
}) {
  if (!loadedBuild) return null;
  const prompts = [t("chat.q_upgrade"), t("chat.q_resist"), t("chat.q_support")];
  return (
    <>
      {prompts.map((q) => (
        <button
          key={q}
          type="button"
          onClick={() => onSendMessage(q)}
          className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-left text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
        >
          <Sparkles className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
          {q}
        </button>
      ))}
    </>
  );
}

function WelcomeSyncButton({
  loadedBuild,
  mobaLoading,
  onSyncLocalPoB,
  t,
}: {
  loadedBuild: MobalyticsBuild | null;
  mobaLoading: boolean;
  onSyncLocalPoB: () => void;
  t: TranslateFn;
}) {
  if (loadedBuild) return null;
  const spinClass = mobaLoading ? "animate-spin" : "";
  return (
    <button
      type="button"
      onClick={onSyncLocalPoB}
      disabled={mobaLoading}
      className="inline-flex items-center gap-2 rounded-md border border-[#7a5828] bg-[#21140b] px-4 py-2 text-xs font-semibold text-[#f3dca4] transition hover:border-[#dfba78] hover:bg-[#2a1a0e] disabled:opacity-50"
    >
      <RefreshCw className={`h-3.5 w-3.5 text-[#dfba78] ${spinClass}`} />
      {t("nav.sync_pob")}
    </button>
  );
}

function WelcomeActionButtons({
  onOpenItemModal,
  onOpenTreeTab,
  onSendMessage,
  locName,
  t,
}: Pick<WelcomeViewProps, "onOpenItemModal" | "onOpenTreeTab" | "onSendMessage" | "locName" | "t">) {
  const sampleArgs = { cls: locName("Ranger"), node: locName("Arcane Archery") };
  return (
    <>
      <button
        type="button"
        onClick={onOpenItemModal}
        className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
      >
        <ClipboardPaste className="h-3.5 w-3.5 text-[#dfba78]" />
        {t("chat.paste_item")}
      </button>
      <button
        type="button"
        onClick={onOpenTreeTab}
        className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
      >
        <Network className="h-3.5 w-3.5 text-[#dfba78]" />
        {t("chat.open_tree")}
      </button>
      <button
        type="button"
        onClick={() => onSendMessage(t("chat.sample_path_q", sampleArgs))}
        className="inline-flex items-center gap-2 rounded-md border border-[#3f2023] bg-[#120a0b] px-3.5 py-2 text-xs font-medium text-[#e6dfd7] transition hover:border-[#dfba78] hover:text-[#f6ead9]"
      >
        <Sparkles className="h-3.5 w-3.5 text-[#dfba78]" />
        {t("chat.sample_path", sampleArgs)}
      </button>
    </>
  );
}

function WelcomeView(props: WelcomeViewProps) {
  return (
    <div className="flex flex-col items-center justify-center px-4 py-14 text-center">
      <img
        src="/logo.png"
        alt="Path of Assistant"
        className="mb-4 h-14 w-14 rounded-md border border-[#7a5828]/80 object-cover shadow-[0_0_30px_rgba(223,186,120,0.2)]"
      />
      <h2 className="font-display text-2xl font-semibold tracking-wide text-[#f6ead9]">
        Path of Assistant
      </h2>
      <p className="mt-2.5 max-w-md text-sm leading-relaxed text-[#a89892]">
        {props.t("chat.welcome")}
      </p>

      <div className="mt-7 flex flex-wrap items-center justify-center gap-2.5">
        <WelcomeSyncButton
          loadedBuild={props.loadedBuild}
          mobaLoading={props.mobaLoading}
          onSyncLocalPoB={props.onSyncLocalPoB}
          t={props.t}
        />
        <WelcomeActionButtons
          onOpenItemModal={props.onOpenItemModal}
          onOpenTreeTab={props.onOpenTreeTab}
          onSendMessage={props.onSendMessage}
          locName={props.locName}
          t={props.t}
        />
        <WelcomeQuickQuestions
          loadedBuild={props.loadedBuild}
          onSendMessage={props.onSendMessage}
          t={props.t}
        />
      </div>
    </div>
  );
}

function UserMessageImages({
  images,
  onOpenLightbox,
  t,
}: {
  images?: string[];
  onOpenLightbox: (dataUrl: string) => void;
  t: TranslateFn;
}) {
  if (!images || images.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {images.map((dataUrl, idx) => (
        <button
          key={idx}
          type="button"
          onClick={() => onOpenLightbox(dataUrl)}
          className="group relative overflow-hidden rounded-md border border-[#4a2023] transition hover:border-[#dfba78]"
          title={t("chat.img_enlarge")}
        >
          <img
            src={dataUrl}
            alt={t("chat.img_alt", { n: idx + 1 })}
            className="h-20 w-20 object-cover transition group-hover:scale-105"
          />
        </button>
      ))}
    </div>
  );
}

function pastedItemCardKey(el: AttachedBuildElement, idx: number): string {
  const rawId = el.data?.card_id;
  return rawId ? String(rawId) : `${el.name}-${idx}`;
}

function PastedItemBadgeIcon({
  hasDps,
  titleClass,
}: {
  hasDps: boolean;
  titleClass: string;
}) {
  if (hasDps) return <Swords className={`h-3.5 w-3.5 shrink-0 ${titleClass}`} />;
  return <Shield className={`h-3.5 w-3.5 shrink-0 ${titleClass}`} />;
}

function UserPastedItemBadge({
  element,
  shownSubtitle,
  locName,
  locStat,
}: {
  element: AttachedBuildElement;
  shownSubtitle: (subtitle: string) => string;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
}) {
  const parsed = element.data?.parsed as ParsedPoEItem | undefined;
  const theme = rarityTheme(parsed?.rarity);
  const statBadge = formatPastedItemStatBadge(parsed);
  const mods = parsed?.mods ?? [];
  const titleText = mods.map(locStat).join("\n") || shownSubtitle(element.subtitle);

  return (
    <div
      title={titleText}
      className={`flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs ${theme.border} ${theme.bg}`}
    >
      <PastedItemBadgeIcon hasDps={Boolean(parsed?.dps)} titleClass={theme.title} />
      <div className="min-w-0">
        <div className={`max-w-[180px] truncate font-semibold leading-tight ${theme.title}`}>
          {locName(element.name)}
        </div>
        <div className="flex items-center gap-1.5 text-[10px] text-[#9e8c88]">
          <span className="max-w-[130px] truncate">{shownSubtitle(element.subtitle)}</span>
          {statBadge && (
            <span className={`rounded border px-1 py-0.2 font-mono text-[10px] ${theme.badge}`}>
              {statBadge}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

function UserPastedItems({
  elements,
  shownSubtitle,
  locName,
  locStat,
}: {
  elements?: AttachedBuildElement[];
  shownSubtitle: (subtitle: string) => string;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
}) {
  const pasted = (elements ?? []).filter((el) => el.data?.source === "pasted_item");
  if (pasted.length === 0) return null;

  return (
    <div className="flex flex-wrap gap-1.5">
      {pasted.map((el, idx) => (
        <UserPastedItemBadge
          key={pastedItemCardKey(el, idx)}
          element={el}
          shownSubtitle={shownSubtitle}
          locName={locName}
          locStat={locStat}
        />
      ))}
    </div>
  );
}

function UserMessageBubble({
  msg,
  onOpenLightbox,
  shownSubtitle,
  locName,
  locStat,
  t,
}: {
  msg: UIMessage;
  onOpenLightbox: (dataUrl: string) => void;
  shownSubtitle: (subtitle: string) => string;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
}) {
  return (
    <div className="max-w-[90%] space-y-2 rounded-lg border border-[#4a1f22] bg-[#160c0d] px-3.5 py-2.5 text-sm leading-relaxed text-[#efe5dc]">
      <UserMessageImages images={msg.images} onOpenLightbox={onOpenLightbox} t={t} />
      <UserPastedItems
        elements={msg.attachedElements}
        shownSubtitle={shownSubtitle}
        locName={locName}
        locStat={locStat}
      />
      <div className="whitespace-pre-wrap">{msg.content}</div>
    </div>
  );
}

function AssistantStatusRow({
  status,
  isLatest,
  ts,
}: {
  status: string;
  isLatest: boolean;
  ts: ServerTextFn;
}) {
  const icon = isLatest ? (
    <Loader2 className="h-3.5 w-3.5 animate-spin text-[#e05252]" />
  ) : (
    <BookOpen className="h-3.5 w-3.5 text-[#c89b54]" />
  );
  return (
    <div className="flex items-center gap-1.5 text-xs text-[#9e8688]">
      {icon}
      <span className="truncate">{ts(status)}</span>
    </div>
  );
}

function AssistantStatusList({
  statuses,
  isStreaming,
  ts,
}: {
  statuses?: string[];
  isStreaming?: boolean;
  ts: ServerTextFn;
}) {
  if (!statuses || statuses.length === 0) return null;
  const lastIdx = statuses.length - 1;
  return (
    <div className="mb-2.5 space-y-1">
      {statuses.map((st, idx) => (
        <AssistantStatusRow
          key={`${st}-${idx}`}
          status={st}
          isLatest={Boolean(isStreaming) && idx === lastIdx}
          ts={ts}
        />
      ))}
    </div>
  );
}

function AssistantErrorBanner({
  error,
  activeEnvKey,
  activeEnvTitle,
  onNewSessionInEnv,
  t,
  ts,
}: {
  error?: string;
  activeEnvKey: string;
  activeEnvTitle: string;
  onNewSessionInEnv: (envKey: string, envTitle: string) => void;
  t: TranslateFn;
  ts: ServerTextFn;
}) {
  if (!error) return null;
  return (
    <div className="mt-2.5 space-y-2 rounded-md border border-[#8f2929]/70 bg-[#220c0e] px-3.5 py-3 text-xs text-[#f3d4d4]">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <div className="font-semibold text-[#f8c8c8]">{t("chat.error_title")}</div>
          <p className="text-[11.5px] leading-relaxed text-[#d9b2b2]">{t("chat.error_body")}</p>
        </div>
        <button
          type="button"
          onClick={() => onNewSessionInEnv(activeEnvKey, activeEnvTitle)}
          className="inline-flex shrink-0 items-center gap-1.5 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-3 py-1.5 text-[11.5px] font-semibold text-white transition hover:brightness-110"
        >
          <Plus className="h-3.5 w-3.5" />
          {t("chat.start_new")}
        </button>
      </div>
      <div className="border-t border-[#4f1d21] pt-1.5 font-mono text-[10.5px] text-[#c78f8f]">
        {ts(error)}
      </div>
    </div>
  );
}

function AssistantSourcesList({ sources }: { sources?: SourceCitation[] }) {
  if (!sources || sources.length === 0) return null;
  return (
    <div className="mt-3 flex flex-wrap gap-1.5 border-t border-[#261315] pt-2.5">
      {sources.map((src) => (
        <a
          key={src.url}
          href={src.url}
          onClick={(e) => void openTradeLink(e, src.url)}
          target="_blank"
          rel="noopener noreferrer"
          className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] ${domainBadgeClass(src.domain)}`}
        >
          <span className="max-w-[160px] truncate">{src.title}</span>
          <ExternalLink className="h-2.5 w-2.5 shrink-0" />
        </a>
      ))}
    </div>
  );
}

function AssistantMessageBody({
  msg,
  props,
}: {
  msg: UIMessage;
  props: ChatInterfacePaneProps;
}) {
  if (msg.content) {
    return (
      <MarkdownRenderer
        content={msg.content}
        passiveLookup={props.passiveLookup}
        allocatedNodeIds={props.allocatedNodeIdSet}
        allocatedDistances={props.allocatedDistances}
        passivePlan={msg.passivePlan}
        pinnedPassiveNodeId={props.pinnedPassive?.node.id ?? null}
        isTreeTabOpen={props.isTreeTabOpen}
        onHoverPassiveNode={props.onHoverPassiveNode}
        onClickPassiveNode={props.onClickPassiveNode}
      />
    );
  }
  if (msg.isStreaming) {
    return (
      <div className="flex items-center gap-2 text-xs text-[#9e8c88]">
        <Loader2 className="h-3.5 w-3.5 animate-spin text-[#e05252]" />
        <span>{props.t("chat.analyzing")}</span>
      </div>
    );
  }
  return null;
}

function AssistantMessageBubble({
  msg,
  props,
}: {
  msg: UIMessage;
  props: ChatInterfacePaneProps;
}) {
  return (
    <div className="w-full border-l-2 border-[#9e2b2b] pl-3.5">
      <AssistantStatusList statuses={msg.statuses} isStreaming={msg.isStreaming} ts={props.ts} />

      {msg.comparisons?.map((card, idx) => (
        <ChatItemComparison
          key={idx}
          card={card}
          onEquipped={props.onItemEquipped}
          onAskAI={props.onAskAboutItem}
          askAIDisabled={props.isStreaming}
        />
      ))}

      <AssistantMessageBody msg={msg} props={props} />

      {msg.passivePlan && (
        <PassivePlanSummary plan={msg.passivePlan} onShow={props.onShowPlanOnTree} />
      )}

      <AssistantErrorBanner
        error={msg.error}
        activeEnvKey={props.activeEnvKey}
        activeEnvTitle={props.activeEnvTitle}
        onNewSessionInEnv={props.onNewSessionInEnv}
        t={props.t}
        ts={props.ts}
      />

      <AssistantSourcesList sources={msg.sources} />
    </div>
  );
}

function MessageRow({
  msg,
  props,
}: {
  msg: UIMessage;
  props: ChatInterfacePaneProps;
}) {
  const alignClass = msg.role === "user" ? "justify-end" : "justify-start";
  return (
    <div className={`flex ${alignClass}`}>
      {msg.role === "user" ? (
        <UserMessageBubble
          msg={msg}
          onOpenLightbox={props.onOpenLightbox}
          shownSubtitle={props.shownSubtitle}
          locName={props.locName}
          locStat={props.locStat}
          t={props.t}
        />
      ) : (
        <AssistantMessageBubble msg={msg} props={props} />
      )}
    </div>
  );
}

function ChatMessageList(props: ChatInterfacePaneProps) {
  const widthClass = props.buildStageOpen ? "" : "mx-auto max-w-3xl";
  const hasOlder = props.visibleCount < props.totalMessages;

  return (
    <div
      ref={props.messagesContainerRef}
      onScroll={props.onMessagesScroll}
      onWheel={props.onMessagesWheel}
      className="flex-1 overflow-y-auto px-4 py-4"
    >
      <div className={`${widthClass} space-y-5`}>
        {hasOlder && (
          <div className="pb-2 text-center text-xs text-[#766b63]">
            {props.t("chat.loading_older")}
          </div>
        )}
        {props.totalMessages === 0 ? (
          <WelcomeView
            loadedBuild={props.loadedBuild}
            mobaLoading={props.mobaLoading}
            onSyncLocalPoB={props.onSyncLocalPoB}
            onOpenItemModal={props.onOpenItemModal}
            onOpenTreeTab={props.onOpenTreeTab}
            onSendMessage={props.onSendMessage}
            locName={props.locName}
            t={props.t}
          />
        ) : (
          props.visibleMessages.map((msg) => (
            <MessageRow key={msg.id} msg={msg} props={props} />
          ))
        )}
        <div ref={props.bottomRef} />
      </div>
    </div>
  );
}

function ChatInterfacePane(props: ChatInterfacePaneProps) {
  const style = props.buildStageOpen ? { width: `${props.chatWidth}px` } : undefined;
  return (
    <aside
      style={style}
      onDragOver={props.onDragOver}
      onDragLeave={props.onDragLeave}
      onDrop={props.onDrop}
      className={asideWidthClass(props.buildStageOpen, props.isDragOver)}
    >
      <ChatPaneHeader {...props} />
      <ChatMessageList {...props} />
      <ChatInterfaceComposer ref={props.composerRef} {...props.composer} />
    </aside>
  );
}

export default React.memo(ChatInterfacePane);
