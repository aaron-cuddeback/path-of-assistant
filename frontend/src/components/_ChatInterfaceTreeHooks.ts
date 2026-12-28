"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CharacterMemory, MobalyticsBuild, PassivePlan, TreeLayoutData } from "@/lib/api";
import { hasActiveDismissalLayer, resolveEscapeDismissal } from "@/lib/chatDismissal";
import {
  type PassiveNodeHighlight,
  buildPassiveNodeLookup,
  computeDistancesFromAllocated,
  getCachedPassiveTreeLayout,
  loadPassiveTreeLayout,
} from "@/lib/passiveTreeLookup";
import { usePassiveRespec } from "@/lib/usePassiveRespec";
import { NO_PASSIVES, type UIMessage, type WorkspaceTab } from "./_ChatInterfaceHelpers";

interface ScopedPassiveHighlight {
  scope: string;
  highlight: PassiveNodeHighlight | null;
}

export interface UsePassiveTreeFocusOptions {
  activeSessionId: string | null;
  loadedBuild: MobalyticsBuild | null;
  activeMemory: CharacterMemory;
  activeVariantIdx: number;
  lang: string;
  messages: UIMessage[];
  setBuildStageOpen: (open: boolean) => void;
  setWorkspaceTab: (tab: WorkspaceTab) => void;
}

export interface UseDismissalLayerOptions {
  hasLightbox: boolean;
  hasPinnedPassive: boolean;
  planCanBeClosed: boolean;
  onCloseLightbox: () => void;
  onClearPinnedPassive: () => void;
  onDismissPassivePlan: () => void;
}

function extractLoadedBuildId(pobXmlPath?: string): string | undefined {
  return /([0-9a-f]{40})\.xml$/.exec(pobXmlPath ?? "")?.[1];
}

function isEditableEventTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return Boolean(target.closest("input, textarea, select"));
}

function usePassiveTreeLayout(
  treeClass: string,
  treeAscendancy: string,
  lang: string,
  treeKey: string
): TreeLayoutData | null {
  const cachedLayout = getCachedPassiveTreeLayout(treeClass, treeAscendancy, lang);
  const [loadedLayout, setLoadedLayout] = useState<{ key: string; data: TreeLayoutData } | null>(
    null
  );

  useEffect(() => {
    if (cachedLayout) return;
    let cancelled = false;
    loadPassiveTreeLayout(treeClass, treeAscendancy, lang)
      .then((data) => {
        if (!cancelled) setLoadedLayout({ key: treeKey, data });
      })
      .catch((err) => {
        console.warn("[ChatInterface] Failed to preload passive tree layout:", err);
      });
    return () => {
      cancelled = true;
    };
  }, [cachedLayout, treeClass, treeAscendancy, lang, treeKey]);

  return cachedLayout ?? (loadedLayout?.key === treeKey ? loadedLayout.data : null);
}

function usePassiveAllocationState(
  loadedBuild: MobalyticsBuild | null,
  activeVariantIdx: number,
  treeLayout: TreeLayoutData | null
) {
  const passiveLookup = useMemo(
    () => (treeLayout ? buildPassiveNodeLookup(treeLayout) : null),
    [treeLayout]
  );
  const activeVariant =
    loadedBuild?.variants?.[activeVariantIdx] || loadedBuild?.variants?.[0] || null;
  const selectedPassiveIds = activeVariant?.passives?.selected_ids ?? NO_PASSIVES;
  const allocatedNodeIdSet = useMemo(() => new Set(selectedPassiveIds), [selectedPassiveIds]);
  const allocatedDistances = useMemo(
    () =>
      passiveLookup && allocatedNodeIdSet.size > 0
        ? computeDistancesFromAllocated(passiveLookup.adj, allocatedNodeIdSet)
        : undefined,
    [passiveLookup, allocatedNodeIdSet]
  );
  return { passiveLookup, activeVariant, selectedPassiveIds, allocatedNodeIdSet, allocatedDistances };
}

function useScopedPassiveHighlight(
  scope: string,
  setBuildStageOpen: (open: boolean) => void,
  setWorkspaceTab: (tab: WorkspaceTab) => void
) {
  const [hoveredState, setHoveredState] = useState<ScopedPassiveHighlight>({
    scope,
    highlight: null,
  });
  const [pinnedState, setPinnedState] = useState<ScopedPassiveHighlight>({
    scope,
    highlight: null,
  });
  const hoveredPassive = hoveredState.scope === scope ? hoveredState.highlight : null;
  const pinnedPassive = pinnedState.scope === scope ? pinnedState.highlight : null;

  const handleHoverPassiveNode = useCallback(
    (hl: PassiveNodeHighlight | null) => setHoveredState({ scope, highlight: hl }),
    [scope]
  );
  const handleClickPassiveNode = useCallback(
    (hl: PassiveNodeHighlight) => {
      setPinnedState((prev) => {
        const cur = prev.scope === scope ? prev.highlight : null;
        return { scope, highlight: cur?.node.id === hl.node.id ? null : { ...hl, pinned: true } };
      });
      setHoveredState({ scope, highlight: null });
      setBuildStageOpen(true);
      setWorkspaceTab("tree");
    },
    [scope, setBuildStageOpen, setWorkspaceTab]
  );
  const handleClearPassiveHighlight = useCallback(() => {
    setPinnedState({ scope, highlight: null });
    setHoveredState({ scope, highlight: null });
  }, [scope]);

  return {
    hoveredPassive,
    pinnedPassive,
    handleHoverPassiveNode,
    handleClickPassiveNode,
    handleClearPassiveHighlight,
  };
}

function useSessionPlanRestore(
  activeSessionId: string | null,
  messages: UIMessage[],
  loadedBuildId: string | undefined,
  showPassivePlan: (plan: PassivePlan | null) => void
): void {
  const restoredPlanSessionRef = useRef<string | null>(null);
  useEffect(() => {
    return () => {
      restoredPlanSessionRef.current = null;
    };
  }, [activeSessionId]);
  useEffect(() => {
    if (!activeSessionId || restoredPlanSessionRef.current === activeSessionId) return;
    const last = messages.findLast((m) => m.passivePlan)?.passivePlan;
    if (!last?.build_id || last.build_id !== loadedBuildId) return;
    restoredPlanSessionRef.current = activeSessionId;
    showPassivePlan(last);
  }, [activeSessionId, messages, loadedBuildId, showPassivePlan]);
}

function usePassivePlanCallbacks(
  clearHighlight: () => void,
  showPassivePlan: (plan: PassivePlan | null) => void,
  setWorkspaceTab: (tab: WorkspaceTab) => void,
  setBuildStageOpen: (open: boolean) => void
) {
  const markPlanOnTree = useCallback(
    (plan: PassivePlan) => {
      clearHighlight();
      showPassivePlan(plan);
      setWorkspaceTab("tree");
    },
    [clearHighlight, showPassivePlan, setWorkspaceTab]
  );
  const showPlanOnTree = useCallback(
    (plan: PassivePlan) => {
      markPlanOnTree(plan);
      setBuildStageOpen(true);
    },
    [markPlanOnTree, setBuildStageOpen]
  );
  return { markPlanOnTree, showPlanOnTree };
}

export function usePassiveTreeFocus(options: UsePassiveTreeFocusOptions) {
  const {
    activeSessionId,
    loadedBuild,
    activeMemory,
    activeVariantIdx,
    lang,
    messages,
    setBuildStageOpen,
    setWorkspaceTab,
  } = options;
  const treeClass = loadedBuild?.class_name || activeMemory.class_name || "";
  const treeAscendancy = loadedBuild?.ascendancy || activeMemory.ascendancy || "";
  const treeKey = `${treeClass}:${treeAscendancy}:${lang}`;
  const treeLayout = usePassiveTreeLayout(treeClass, treeAscendancy, lang, treeKey);
  const allocation = usePassiveAllocationState(loadedBuild, activeVariantIdx, treeLayout);
  const highlightScope = `${activeSessionId}|${treeKey}|${activeVariantIdx}`;
  const highlights = useScopedPassiveHighlight(highlightScope, setBuildStageOpen, setWorkspaceTab);
  // Must run before E17 session-plan restore so dismiss() executes first.
  const rawPassiveRespec = usePassiveRespec(activeSessionId);
  const passiveRespec = useMemo(
    () => ({
      options: rawPassiveRespec.options,
      setOptions: rawPassiveRespec.setOptions,
      running: rawPassiveRespec.running,
      error: rawPassiveRespec.error,
      plan: rawPassiveRespec.plan,
      show: rawPassiveRespec.show,
      dismiss: rawPassiveRespec.dismiss,
      run: rawPassiveRespec.run,
    }),
    [
      rawPassiveRespec.options,
      rawPassiveRespec.setOptions,
      rawPassiveRespec.running,
      rawPassiveRespec.error,
      rawPassiveRespec.plan,
      rawPassiveRespec.show,
      rawPassiveRespec.dismiss,
      rawPassiveRespec.run,
    ]
  );
  const planActions = usePassivePlanCallbacks(
    highlights.handleClearPassiveHighlight,
    passiveRespec.show,
    setWorkspaceTab,
    setBuildStageOpen
  );
  const loadedBuildId = extractLoadedBuildId(loadedBuild?.pob_xml_path);
  useSessionPlanRestore(activeSessionId, messages, loadedBuildId, passiveRespec.show);
  const planIsStale =
    Boolean(passiveRespec.plan?.build_id) && passiveRespec.plan?.build_id !== loadedBuildId;

  return {
    treeClass,
    treeAscendancy,
    treeKey,
    treeLayout,
    ...allocation,
    passiveRespec,
    passivePlan: passiveRespec.plan,
    dismissPassivePlan: passiveRespec.dismiss,
    planIsStale,
    pinnedPassive: highlights.pinnedPassive,
    activePassiveHighlight: highlights.hoveredPassive ?? highlights.pinnedPassive,
    handleHoverPassiveNode: highlights.handleHoverPassiveNode,
    handleClickPassiveNode: highlights.handleClickPassiveNode,
    handleClearPassiveHighlight: highlights.handleClearPassiveHighlight,
    ...planActions,
  };
}

export function useDismissalLayer(options: UseDismissalLayerOptions): void {
  const {
    hasLightbox,
    hasPinnedPassive,
    planCanBeClosed,
    onCloseLightbox,
    onClearPinnedPassive,
    onDismissPassivePlan,
  } = options;
  const active = hasActiveDismissalLayer({ hasLightbox, hasPinnedPassive, planCanBeClosed });

  useEffect(() => {
    if (!active) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const target = resolveEscapeDismissal({
        hasLightbox,
        hasPinnedPassive,
        planCanBeClosed,
        defaultPrevented: e.defaultPrevented,
        key: e.key,
        isEditableTarget: isEditableEventTarget(e.target),
      });
      if (target === "lightbox") onCloseLightbox();
      else if (target === "pinned_passive") onClearPinnedPassive();
      else if (target === "passive_plan") onDismissPassivePlan();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    active,
    hasLightbox,
    hasPinnedPassive,
    planCanBeClosed,
    onCloseLightbox,
    onClearPinnedPassive,
    onDismissPassivePlan,
  ]);
}

export function useChatModalControls() {
  const [itemModalOpen, setItemModalOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsAtUsage, setSettingsAtUsage] = useState(false);
  const [memoryModalOpen, setMemoryModalOpen] = useState(false);
  const openItemModal = useCallback(() => setItemModalOpen(true), []);
  const closeItemModal = useCallback(() => setItemModalOpen(false), []);
  const openSettings = useCallback(() => setSettingsOpen(true), []);
  const openUsageSettings = useCallback(() => {
    setSettingsAtUsage(true);
    setSettingsOpen(true);
  }, []);
  const closeSettings = useCallback(() => {
    setSettingsOpen(false);
    setSettingsAtUsage(false);
  }, []);
  const openMemory = useCallback(() => setMemoryModalOpen(true), []);
  const closeMemory = useCallback(() => setMemoryModalOpen(false), []);
  return {
    itemModalOpen, settingsOpen, settingsAtUsage, memoryModalOpen,
    openItemModal, closeItemModal, openSettings, openUsageSettings, closeSettings, openMemory, closeMemory,
  };
}
