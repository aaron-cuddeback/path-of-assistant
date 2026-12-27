"use client";

import { useCallback, useMemo, useRef } from "react";
import { MapPin } from "lucide-react";
import type { ClientLogState, PassivePlan } from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import type { ChatInterfaceComposerProps } from "./_ChatInterfaceComposer";
import {
  type TranslateFn,
  buildLocalizationInputs,
  isPoeItemText,
  resolveComposerPlaceholder,
  summarizeMemory,
} from "./_ChatInterfaceHelpers";
import {
  type ComposerHandle,
  useChatScroll,
  useChatSessionController,
  useComposerAttachments,
  useOverlayAndUpdateSync,
  useWorkbenchLayout,
} from "./_ChatInterfaceHooks";
import ChatInterfaceModals from "./_ChatInterfaceModals";
import ChatInterfacePane from "./_ChatInterfacePane";
import ChatInterfaceSidebar from "./_ChatInterfaceSidebar";
import { useChatModalControls, useDismissalLayer, usePassiveTreeFocus } from "./_ChatInterfaceTreeHooks";
import ChatInterfaceWorkspace from "./_ChatInterfaceWorkspace";

function buildZoneChip(clientLog: ClientLogState | null, t: TranslateFn) {
  if (!clientLog?.zone) return null;
  const charLine = clientLog.character_name ? `\n${t("common.character")}: ${clientLog.character_name}` : "";
  return (
    <span className="inline-flex min-w-0 items-center gap-1 rounded border border-[#321e20] bg-[#190e10] px-2 py-1 text-[11px] text-[#d6c9bf]" title={t("zone.tip") + charLine}>
      <MapPin className="h-3 w-3 shrink-0 text-[#dfba78]" />
      <span className="max-w-[160px] truncate">{clientLog.zone}</span>
      {clientLog.area_level ? <span className="text-[#dfba78]">L{clientLog.area_level}</span> : null}
      {clientLog.character_level ? <span className="shrink-0 text-[#9c8985]">· Lv {clientLog.character_level}</span> : null}
    </span>
  );
}

function ResizeHandle({ isResizing, title, onMouseDown }: { isResizing: boolean; title: string; onMouseDown: () => void }) {
  const tone = isResizing ? "bg-[#e2b66d]" : "bg-[#241113] hover:bg-[#8f2929]";
  return (
    <div onMouseDown={onMouseDown} className={`group relative z-20 w-1.5 shrink-0 cursor-col-resize transition ${tone}`} title={title}>
      <div className="pointer-events-none absolute left-1/2 top-1/2 h-12 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full bg-[#6e3a3e] group-hover:bg-[#e2b66d]" />
    </div>
  );
}

export default function ChatInterface() {
  const { lang, t, ts } = useI18n();
  const composerRef = useRef<ComposerHandle | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const markPlanOnTreeRef = useRef<(plan: PassivePlan) => void>(() => {});
  const shownSubtitleRef = useRef<(subtitle: string) => string>((subtitle) => subtitle);
  const markPlanOnTree = useCallback((plan: PassivePlan) => markPlanOnTreeRef.current(plan), []);
  const shownSubtitle = useCallback((subtitle: string) => shownSubtitleRef.current(subtitle), []);

  const layout = useWorkbenchLayout();
  const modals = useChatModalControls();
  const attachments = useComposerAttachments({ composerRef, t });
  const session = useChatSessionController({
    composerRef, attachedElements: attachments.attachedElements, attachedImages: attachments.attachedImages,
    clearAttachedElements: attachments.clearAttachedElements, clearAttachments: attachments.clearAttachments,
    setBuildStageOpen: layout.setBuildStageOpen, setWorkspaceTab: layout.setWorkspaceTab,
    markPlanOnTree, shownSubtitle, t,
  });
  const scroll = useChatScroll({
    activeSessionId: session.state.activeSessionId, messages: session.state.messages,
    visibleCount: session.state.visibleCount, followChatRef: session.followChatRef,
    onStepVisibleCount: session.stepVisibleCount,
  });
  const tree = usePassiveTreeFocus({
    activeSessionId: session.state.activeSessionId, loadedBuild: session.state.loadedBuild,
    activeMemory: session.state.activeMemory, activeVariantIdx: session.state.activeVariantIdx,
    lang, messages: session.state.messages,
    setBuildStageOpen: layout.setBuildStageOpen, setWorkspaceTab: layout.setWorkspaceTab,
  });
  markPlanOnTreeRef.current = tree.markPlanOnTree;
  const sync = useOverlayAndUpdateSync({
    settingsOpen: modals.settingsOpen, activeSessionIdRef: session.activeSessionIdRef, dispatch: session.dispatch,
  });
  const closeLightbox = useCallback(() => attachments.setLightboxImage(null), [attachments.setLightboxImage]);
  const isTreeTabOpen = layout.buildStageOpen && layout.workspaceTab === "tree";
  const buildSessionId = session.state.loadedBuild ? session.state.activeSessionId : null;
  useDismissalLayer({
    hasLightbox: Boolean(attachments.lightboxImage), hasPinnedPassive: Boolean(tree.pinnedPassive),
    planCanBeClosed: Boolean(tree.passivePlan) && isTreeTabOpen,
    onCloseLightbox: closeLightbox, onClearPinnedPassive: tree.handleClearPassiveHighlight,
    onDismissPassivePlan: tree.dismissPassivePlan,
  });

  const locInputs = buildLocalizationInputs(
    session.state.activeMemory, session.state.sessions, session.state.loadedBuild,
    session.state.activeVariantIdx, attachments.attachedElements, scroll.visibleMessages
  );
  const { locName, locStat } = useLocalizedGameTexts(locInputs.names, locInputs.stats);
  shownSubtitleRef.current = (subtitle: string) =>
    subtitle.split(" • ").map((part) => locName(ts(part))).join(" • ");
  const memSummary = summarizeMemory(session.state.activeMemory, t, locName);
  const zoneChip = useMemo(() => buildZoneChip(sync.clientLog, t), [sync.clientLog, t]);
  const composerPlaceholder = resolveComposerPlaceholder(
    attachments.attachedImages.length, attachments.attachedElements.length, layout.buildStageOpen, t
  );
  const handleInsertItem = useCallback((rawItemText: string) => {
    if (isPoeItemText(rawItemText)) attachments.attachPastedItemText(rawItemText);
    else composerRef.current?.insertText(rawItemText);
  }, [attachments.attachPastedItemText]);

  const composer = useMemo<ChatInterfaceComposerProps>(() => ({
    buildStageOpen: layout.buildStageOpen, loadedBuild: session.state.loadedBuild,
    undoingLocal: session.state.undoingLocal, isStreaming: session.state.isStreaming,
    settingsOpen: modals.settingsOpen, isDragOver: attachments.isDragOver,
    attachedElements: attachments.attachedElements, attachedImages: attachments.attachedImages,
    imageNotice: attachments.imageNotice, composerPlaceholder, imageInputRef,
    onOpenItemModal: modals.openItemModal, onUndoLocalChanges: session.handleUndoLocalChanges,
    onOpenUsageSettings: modals.openUsageSettings,
    onRemovePastedElement: attachments.removePastedElement, onRemoveBuildElement: attachments.removeBuildElement,
    onOpenLightbox: attachments.setLightboxImage, onRemoveImage: attachments.removeImage,
    onDismissImageNotice: attachments.dismissImageNotice, onAttachImageFiles: attachments.attachImageFiles,
    onAttachPastedItemText: attachments.attachPastedItemText, onStop: session.handleStop,
    onSend: session.sendMessage, shownSubtitle, locName, locStat, t,
  }), [
    layout.buildStageOpen, session.state.loadedBuild, session.state.undoingLocal,
    session.state.isStreaming, modals.settingsOpen, attachments.isDragOver,
    attachments.attachedElements, attachments.attachedImages, attachments.imageNotice,
    composerPlaceholder, modals.openItemModal, session.handleUndoLocalChanges,
    modals.openUsageSettings, attachments.removePastedElement, attachments.removeBuildElement,
    attachments.setLightboxImage, attachments.removeImage, attachments.dismissImageNotice,
    attachments.attachImageFiles, attachments.attachPastedItemText, session.handleStop,
    session.sendMessage, shownSubtitle, locName, locStat, t,
  ]);

  return (
    <div className="vaal-bg flex h-screen overflow-hidden">
      {layout.sidebarOpen && (
        <ChatInterfaceSidebar
          envGroups={session.envGroups} activeEnvKey={session.state.activeEnvKey}
          activeSessionId={session.state.activeSessionId} onNewSession={session.handleNewSessionInEnv}
          onLoadSession={session.loadSession} onDeleteSession={session.handleDeleteSession}
          locName={locName} t={t}
        />
      )}
      {layout.buildStageOpen && (
        <ChatInterfaceWorkspace
          mobaUrl={session.state.mobaUrl} mobaLoading={session.state.mobaLoading}
          mobaError={session.state.mobaError} overlayLaunching={session.state.overlayLaunching}
          overlayStatus={session.state.overlayStatus} memSummary={memSummary}
          updateBadge={sync.updateBadge} workspaceTab={layout.workspaceTab}
          activeSessionId={session.state.activeSessionId} activeVariant={tree.activeVariant}
          activeVariantIdx={session.state.activeVariantIdx} loadedBuild={session.state.loadedBuild}
          undoingLocal={session.state.undoingLocal} zoneChip={zoneChip}
          passiveRespec={tree.passiveRespec} planIsStale={tree.planIsStale}
          treeKey={tree.treeKey} treeClass={tree.treeClass} treeAscendancy={tree.treeAscendancy}
          selectedPassiveIds={tree.selectedPassiveIds} treeLayout={tree.treeLayout}
          activePassiveHighlight={tree.activePassiveHighlight} passivePlan={tree.passivePlan}
          onToggleSidebar={layout.toggleSidebar} onMobaUrlChange={session.setMobaUrl}
          onLoadMobalytics={session.handleLoadMobalytics} onSyncLocalPoB={session.handleSyncLocalPoB}
          onLaunchOverlay={session.handleLaunchOverlay} onOpenMemory={modals.openMemory}
          onOpenSettings={modals.openSettings} onHideBuildStage={layout.hideBuildStage}
          onSelectTab={layout.setWorkspaceTab} onSelectVariant={session.setActiveVariantIdx}
          onSelectElement={attachments.attachElement} onClearPassiveHighlight={tree.handleClearPassiveHighlight}
          onUndoLocalChanges={session.handleUndoLocalChanges} locName={locName} locStat={locStat} t={t} ts={ts}
        />
      )}
      {layout.buildStageOpen && (
        <ResizeHandle isResizing={layout.isResizing} title={t("nav.resize_tip")} onMouseDown={layout.startResizing} />
      )}
      <ChatInterfacePane
        buildStageOpen={layout.buildStageOpen} chatWidth={layout.chatWidth}
        isWideChat={layout.isWideChat} isDragOver={attachments.isDragOver}
        activeEnvKey={session.state.activeEnvKey} activeEnvTitle={session.state.activeEnvTitle}
        zoneChip={zoneChip} mobaUrl={session.state.mobaUrl} mobaLoading={session.state.mobaLoading}
        mobaError={session.state.mobaError} overlayLaunching={session.state.overlayLaunching}
        overlayStatus={session.state.overlayStatus} loadedBuild={session.state.loadedBuild}
        memSummary={memSummary} updateBadge={sync.updateBadge}
        messagesContainerRef={scroll.messagesContainerRef} bottomRef={scroll.bottomRef}
        composerRef={composerRef} totalMessages={session.state.messages.length}
        visibleCount={session.state.visibleCount} visibleMessages={scroll.visibleMessages}
        isStreaming={session.state.isStreaming} passiveLookup={tree.passiveLookup}
        allocatedNodeIdSet={tree.allocatedNodeIdSet} allocatedDistances={tree.allocatedDistances}
        pinnedPassive={tree.pinnedPassive} isTreeTabOpen={isTreeTabOpen}
        composer={composer} onDragOver={attachments.handleDragOver}
        onDragLeave={attachments.handleDragLeave} onDrop={attachments.handleDrop}
        onToggleSidebar={layout.toggleSidebar} onMobaUrlChange={session.setMobaUrl}
        onLoadMobalytics={session.handleLoadMobalytics} onSyncLocalPoB={session.handleSyncLocalPoB}
        onLaunchOverlay={session.handleLaunchOverlay} onOpenBuildStage={layout.openBuildStage}
        onOpenTreeTab={layout.openTreeTab} onOpenMemory={modals.openMemory}
        onOpenSettings={modals.openSettings} onToggleChatWidth={layout.toggleChatWidth}
        onMessagesScroll={scroll.handleMessagesScroll} onMessagesWheel={scroll.handleMessagesWheel}
        onOpenItemModal={modals.openItemModal} onSendMessage={session.sendMessage}
        onOpenLightbox={attachments.setLightboxImage} onItemEquipped={session.handleItemEquipped}
        onAskAboutItem={session.handleAskAboutItem} onHoverPassiveNode={tree.handleHoverPassiveNode}
        onClickPassiveNode={tree.handleClickPassiveNode} onShowPlanOnTree={tree.showPlanOnTree}
        onNewSessionInEnv={session.handleNewSessionInEnv} shownSubtitle={shownSubtitle}
        locName={locName} locStat={locStat} t={t} ts={ts}
      />
      <ChatInterfaceModals
        itemModalOpen={modals.itemModalOpen} onCloseItemModal={modals.closeItemModal}
        onInsertItem={handleInsertItem} buildSessionId={buildSessionId}
        onEquipped={session.handleItemEquipped} onAskAI={session.handleAskAboutItem}
        askAIDisabled={session.state.isStreaming} settingsOpen={modals.settingsOpen}
        settingsAtUsage={modals.settingsAtUsage} onCloseSettings={modals.closeSettings}
        memoryModalOpen={modals.memoryModalOpen} activeSessionId={session.state.activeSessionId}
        activeTitle={session.state.activeTitle} activeMemory={session.state.activeMemory}
        onCloseMemory={modals.closeMemory} onSaveMemory={session.handleSaveMemory}
        lightboxImage={attachments.lightboxImage} onCloseLightbox={closeLightbox} t={t}
      />
    </div>
  );
}
