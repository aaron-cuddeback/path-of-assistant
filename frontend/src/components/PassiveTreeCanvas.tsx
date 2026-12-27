"use client";

import { useCallback, useRef } from "react";
import { Crosshair, Loader2, Minus, Plus, X } from "lucide-react";
import {
  type AttachedBuildElement,
  type PassivePlan,
  type PassivePlanNode,
  type TreeLayoutData,
  type TreeLayoutNode,
} from "@/lib/api";
import {
  WEAPON_SET_COLORS,
  type PassiveNodeHighlight,
} from "@/lib/passiveTreeLookup";
import { useI18n } from "@/lib/i18n";
import {
  type CameraState,
  HIGHLIGHT_COLORS,
  type HighlightBadgeSpec,
  buildHighlightBadgeSpec,
  renderTreeCanvas,
  useCameraControls,
  useCanvasPointerHandlers,
  useCanvasResizeRedraw,
  useDerivedTreeData,
  useHighlightAndPlanEffects,
  useTreeLayoutLoader,
} from "./_PassiveTreeCanvasEngine";

const NODE_TYPES: Record<string, string> = {
  keystone: "Keystone",
  notable: "Notable",
  jewel: "Jewel Socket",
  small: "Small Passive",
};

interface PassiveTreeCanvasProps {
  characterClass: string;
  ascendancy: string;
  selectedIds: string[];
  onSelectElement: (el: AttachedBuildElement) => void;
  layoutData?: TreeLayoutData | null;
  highlightedNode?: PassiveNodeHighlight | null;
  onClearHighlight?: () => void;
  /** Passives taken with weapon set points, by set number */
  weaponSetNodes?: Record<string, string[]>;
  /** The set PoB2 calculates with: the other sets' passives are drawn hollow */
  activeWeaponSet?: number;
  /** The respec helper's result. A chat link shows on top of it and gives way to it again. */
  plan?: PassivePlan | null;
}

function TreeLegendCard({
  selectedCount,
  usedSets,
  plan,
  planNodesCount,
}: {
  selectedCount: number;
  usedSets: number[];
  plan?: PassivePlan | null;
  planNodesCount: number;
}) {
  const { t } = useI18n();
  return (
      <div className="pointer-events-none absolute right-3.5 top-3.5 z-10 rounded-md border border-[#2c1618] bg-[#0d0809]/85 px-2.5 py-1.5 text-[11px] text-[#b8a5a1]">
        {selectedCount > 0 ? (
          <span>{t("tree.legend_build", { count: selectedCount })}</span>
        ) : (
          <span>{t("tree.legend_empty")}</span>
        )}
        {(usedSets.length > 0 || planNodesCount > 0) && (
          <ul className="mt-1 flex flex-wrap justify-end gap-x-3 gap-y-0.5">
            {[
              { label: t("respec.shared"), color: WEAPON_SET_COLORS[0] as string, mark: "" },
              ...usedSets.map((n) => ({ label: t("respec.set", { n }), color: WEAPON_SET_COLORS[n] as string, mark: "" })),
              ...(plan?.remove.length
                ? [{ label: t("respec.legend_refund"), color: HIGHLIGHT_COLORS.remove.ring, mark: "×" }]
                : []),
              ...(plan?.add.length ? [{ label: t("respec.legend_take"), color: HIGHLIGHT_COLORS.add.ring, mark: "1" }] : []),
            ].map(({ label, color, mark }) => (
              <li key={label} className="flex items-center gap-1">
                <span
                  aria-hidden="true"
                  className="flex h-3 w-3 items-center justify-center rounded-full text-[9px] font-bold leading-none text-black"
                  style={{ backgroundColor: color }}
                >
                  {mark}
                </span>
                {label}
              </li>
            ))}
          </ul>
        )}
      </div>
  );
}

function HighlightedNodeOverlayCard({
  highlightedNode,
  highlightedBadge,
  onClearHighlight,
}: {
  highlightedNode: PassiveNodeHighlight;
  highlightedBadge: HighlightBadgeSpec;
  onClearHighlight?: () => void;
}) {
  const { t } = useI18n();
  return (
        <div
          className={`absolute bottom-3 left-3 z-20 max-w-[230px] rounded-md border ${highlightedBadge.border} bg-[#0e090a]/95 px-2.5 py-2 shadow-xl backdrop-blur-sm`}
        >
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-1">
                <span className={`font-display text-[11px] font-semibold leading-tight ${highlightedBadge.title}`}>
                  {highlightedNode.node.ln || highlightedNode.node.n}
                </span>
                <span className="rounded bg-[#1e130b] px-1 py-0.5 text-[8.5px] uppercase text-[#e2b66d]">
                  {highlightedNode.node.t}
                </span>
              </div>
              {highlightedNode.node.ln && (
                <div className="text-[9.5px] text-[#9c8985]">({highlightedNode.node.n})</div>
              )}
              <span
                className={`mt-1 inline-block rounded px-1.5 py-0.5 text-[9.5px] font-medium ${highlightedBadge.pill}`}
              >
                {highlightedBadge.label}
              </span>
            </div>
            {onClearHighlight && (
              <button
                type="button"
                onClick={onClearHighlight}
                className="rounded p-0.5 text-[#9c8985] transition hover:bg-[#241214] hover:text-[#f3e9dc]"
                title={t("tree.close_highlight")}
                aria-label={t("tree.close_highlight")}
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
          {highlightedNode.node.s.length > 0 && (
            <ul className="mt-1.5 space-y-0.5 text-[10px] leading-snug text-[#dfd8cf]">
              {highlightedNode.node.s.slice(0, 4).map((st, i) => (
                <li key={i}>• {st}</li>
              ))}
            </ul>
          )}
        </div>
  );
}

function HoveredNodeOverlayCard({
  hovered,
  containerRef,
  planEntry,
}: {
  hovered: { node: TreeLayoutNode; screenX: number; screenY: number };
  containerRef: React.RefObject<HTMLDivElement | null>;
  planEntry?: { entry: PassivePlanNode; action: "add" | "remove" };
}) {
  const { t, ts } = useI18n();
  const containerWidth = containerRef.current?.clientWidth ?? 600;
  return (
        <div
          style={{
            left: Math.min(hovered.screenX + 14, containerWidth - 260),
            top: Math.max(12, hovered.screenY - 10),
          }}
          className="pointer-events-none absolute z-20 w-60 rounded-md border border-[#7a5828] bg-[#0e090a]/95 p-2.5 shadow-2xl"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="font-display text-xs font-semibold text-[#f3dca4]">
                {hovered.node.ln || hovered.node.n}
              </div>
              {hovered.node.ln && (
                <div className="text-[10px] text-[#9c8985]">({hovered.node.n})</div>
              )}
            </div>
            <span className="shrink-0 rounded bg-[#1e130b] px-1.5 py-0.5 text-[9px] uppercase text-[#e2b66d]">
              {NODE_TYPES[hovered.node.t] ? ts(NODE_TYPES[hovered.node.t]) : hovered.node.t}
            </span>
          </div>
          {planEntry && (
            <div
              className="mt-1 text-[11px] font-semibold"
              style={{ color: HIGHLIGHT_COLORS[planEntry.action].ring }}
            >
              {planEntry.action === "add"
                ? `${t("respec.legend_take")} ${planEntry.entry.step}`
                : t("respec.legend_refund")}
            </div>
          )}
          {hovered.node.s.length > 0 && (
            <ul className="mt-1.5 space-y-0.5 text-[11px] text-[#dfd8cf]">
              {hovered.node.s.map((st, i) => (
                <li key={i}>• {st}</li>
              ))}
            </ul>
          )}
          <div className="mt-1.5 text-[10px] text-[#9c8985]">{t("tree.click_attach")}</div>
        </div>
  );
}

function TreeZoomControlsOverlay({
  onZoomIn,
  onZoomOut,
  onCenter,
}: {
  onZoomIn: () => void;
  onZoomOut: () => void;
  onCenter: () => void;
}) {
  const { t } = useI18n();
  return (
      <div className="absolute left-3.5 top-3.5 z-10 flex flex-col gap-1.5">
        <button
          onClick={onZoomIn}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-[#3a1e20] bg-[#160d10]/90 text-[#f3e9dc] transition hover:border-[#dfba78]"
          title={t("tree.zoom_in")}
        >
          <Plus className="h-4 w-4" />
        </button>
        <button
          onClick={onZoomOut}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-[#3a1e20] bg-[#160d10]/90 text-[#f3e9dc] transition hover:border-[#dfba78]"
          title={t("tree.zoom_out")}
        >
          <Minus className="h-4 w-4" />
        </button>
        <button
          onClick={onCenter}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-[#3a1e20] bg-[#160d10]/90 text-[#dfba78] transition hover:border-[#dfba78]"
          title={t("tree.center")}
        >
          <Crosshair className="h-4 w-4" />
        </button>
      </div>
  );
}

export default function PassiveTreeCanvas({
  characterClass,
  ascendancy,
  selectedIds,
  onSelectElement,
  layoutData,
  highlightedNode,
  onClearHighlight,
  weaponSetNodes,
  activeWeaponSet = 1,
  plan,
}: PassiveTreeCanvasProps) {
  const { lang, t } = useI18n();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const pulsePhaseRef = useRef<number>(0);
  const camRef = useRef<CameraState>({ x: 0, y: 0, scale: 0.032 });

  const { layout, loading } = useTreeLayoutLoader(characterClass, ascendancy, lang, layoutData);
  const derived = useDerivedTreeData({ layout, selectedIds, weaponSetNodes, plan, highlightedNode });
  const { selectedSet, nodeMap, setOfNode, usedSets, planNodes, previewPath, previewPathSet } = derived;

  const draw = useCallback(() => {
    if (!canvasRef.current || !layout) return;
    renderTreeCanvas(canvasRef.current, camRef.current, { layout, nodeMap, selectedSet, setOfNode, activeWeaponSet, planNodes, highlightedNode, previewPath, previewPathSet, pulsePhase: pulsePhaseRef.current });
  }, [layout, nodeMap, selectedSet, setOfNode, activeWeaponSet, planNodes, highlightedNode, previewPath, previewPathSet]);

  const camera = useCameraControls({ camRef, canvasRef, layout, nodeMap, selectedIds, planNodes, draw });
  useHighlightAndPlanEffects({ layout, selectedIds, plan, highlightedNode, nodeMap, camera, pulsePhaseRef, draw });
  useCanvasResizeRedraw(containerRef, draw);
  const pointers = useCanvasPointerHandlers({ canvasRef, layout, camera, draw, highlightedNode, onClearHighlight, onSelectElement });

  const zoomBy = (factor: number) => {
    camera.stopCameraAnimation();
    camera.savedCamRef.current = null;
    camRef.current.scale = Math.min(0.25, Math.max(0.015, camRef.current.scale * factor));
    draw();
  };

  const highlightedBadge = buildHighlightBadgeSpec(highlightedNode, previewPath, t);

  return (
    <div
      ref={containerRef}
      // Shorter in a low window, so that the page can still be scrolled from below the tree
      className="relative h-[clamp(340px,calc(100vh-380px),540px)] w-full overflow-hidden rounded-xl border border-[#2c1517] bg-[#040406]"
    >
      {loading && (
        <div className="absolute inset-0 z-10 flex items-center justify-center gap-2 bg-black/70 text-xs text-[#dfba78]">
          <Loader2 className="h-4 w-4 animate-spin" />
          {t("tree.loading")}
        </div>
      )}

      {/* Floating Zoom & Center Controls */}
      <TreeZoomControlsOverlay
        onZoomIn={() => zoomBy(1.28)}
        onZoomOut={() => zoomBy(0.78)}
        onCenter={() => {
          onClearHighlight?.();
          if (!camera.showPlan()) camera.centerOnBuild();
        }}
      />

      {/* Top-right Legend */}
      <TreeLegendCard selectedCount={selectedIds.length} usedSets={usedSets} plan={plan} planNodesCount={planNodes.size} />

      <canvas
        ref={canvasRef}
        onMouseDown={pointers.onMouseDown}
        onMouseMove={pointers.onMouseMove}
        onMouseUp={pointers.onMouseUp}
        onMouseLeave={() => {
          pointers.dragRef.current.active = false;
          pointers.setHovered(null);
        }}
        className="h-full w-full cursor-grab active:cursor-grabbing"
      />

      {/* Chat-Linked Highlighted Node Card (compact bottom-left) */}
      {highlightedNode && highlightedBadge && (
        <HighlightedNodeOverlayCard
          highlightedNode={highlightedNode}
          highlightedBadge={highlightedBadge}
          onClearHighlight={onClearHighlight}
        />
      )}

      {/* Canvas Hover Tooltip */}
      {pointers.hovered && (
        <HoveredNodeOverlayCard
          hovered={pointers.hovered}
          containerRef={containerRef}
          planEntry={planNodes.get(pointers.hovered.node.id)}
        />
      )}
    </div>
  );
}
