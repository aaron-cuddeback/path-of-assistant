import {
  type MutableRefObject,
  type RefObject,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  type AttachedBuildElement,
  type PassivePlan,
  type PassivePlanNode,
  type TreeLayoutData,
  type TreeLayoutNode,
} from "@/lib/api";
import {
  WEAPON_SET_COLORS,
  type PassiveNodeAction,
  type PassiveNodeHighlight,
  findShortestPathToNode,
  getCachedPassiveTreeLayout,
  loadPassiveTreeLayout,
} from "@/lib/passiveTreeLookup";
import { type useI18n } from "@/lib/i18n";

export const HIGHLIGHT_COLORS: Record<
  PassiveNodeAction,
  { ring: string; fill: string; glow: string; haloRgb: string }
> = {
  remove: { ring: "#f87171", fill: "#fecaca", glow: "rgba(248, 113, 113, 0.85)", haloRgb: "248, 113, 113" },
  add: { ring: "#34d399", fill: "#a7f3d0", glow: "rgba(52, 211, 153, 0.85)", haloRgb: "52, 211, 153" },
  allocated: { ring: "#fbbf24", fill: "#fef08a", glow: "rgba(251, 191, 36, 0.85)", haloRgb: "251, 191, 36" },
  neutral: { ring: "#cbd5e1", fill: "#e2e8f0", glow: "rgba(203, 213, 225, 0.7)", haloRgb: "203, 213, 225" },
};

const BASE_NODE_RADIUS: Record<string, number> = {
  keystone: 5.4,
  notable: 3.6,
  jewel: 3.8,
  start: 5.0,
};

export type PlanEntryMap = Map<string, { entry: PassivePlanNode; action: "add" | "remove" }>;
export type CameraState = { x: number; y: number; scale: number };

interface CanvasView {
  ctx: CanvasRenderingContext2D;
  width: number;
  height: number;
  scale: number;
  toScreenX: (wx: number) => number;
  toScreenY: (wy: number) => number;
}

export interface DrawSceneInput {
  layout: TreeLayoutData;
  nodeMap: Map<string, TreeLayoutNode>;
  selectedSet: Set<string>;
  setOfNode: Map<string, number>;
  activeWeaponSet: number;
  planNodes: PlanEntryMap;
  highlightedNode?: PassiveNodeHighlight | null;
  previewPath: { path: string[]; points: number } | null;
  previewPathSet: Set<string> | null;
  pulsePhase: number;
}

function pushAdjacencyEdge(adjacency: Map<string, string[]>, from: string, to: string): void {
  const existing = adjacency.get(from);
  if (existing) existing.push(to);
  else adjacency.set(from, [to]);
}

function buildGraphIndex(layout: TreeLayoutData | null) {
  const nodeMap = new Map<string, TreeLayoutNode>();
  const adj = new Map<string, string[]>();
  if (!layout) return { nodeMap, adj };
  for (const n of layout.nodes) nodeMap.set(n.id, n);
  for (const [a, b] of layout.edges) {
    pushAdjacencyEdge(adj, a, b);
    pushAdjacencyEdge(adj, b, a);
  }
  return { nodeMap, adj };
}

function prefersReducedMotion(): boolean {
  if (typeof window === "undefined") return false;
  return Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
}

function isOutsideHorizontal(sx: number, width: number, margin: number): boolean {
  return sx < -margin || sx > width + margin;
}

function isInBounds(sx: number, sy: number, view: CanvasView, margin: number): boolean {
  if (isOutsideHorizontal(sx, view.width, margin)) return false;
  return sy >= -margin && sy <= view.height + margin;
}

function resizeBackingCanvas(canvas: HTMLCanvasElement, targetW: number, targetH: number): void {
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
}

function readDevicePixelRatio(): number {
  return window.devicePixelRatio ? window.devicePixelRatio : 1;
}

function prepareCanvasView(canvas: HTMLCanvasElement, cam: CameraState): CanvasView | null {
  const ctx = canvas.getContext("2d");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!ctx || width * height === 0) return null;
  const dpr = readDevicePixelRatio();
  resizeBackingCanvas(canvas, Math.floor(width * dpr), Math.floor(height * dpr));
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = "#040406";
  ctx.fillRect(0, 0, width, height);
  return {
    ctx,
    width,
    height,
    scale: cam.scale,
    toScreenX: (wx: number) => (wx - cam.x) * cam.scale + width / 2,
    toScreenY: (wy: number) => (wy - cam.y) * cam.scale + height / 2,
  };
}

function classifyEdgePair(
  aId: string,
  bId: string,
  scene: DrawSceneInput
): { pair: [TreeLayoutNode, TreeLayoutNode]; active: boolean } | null {
  const a = scene.nodeMap.get(aId);
  const b = scene.nodeMap.get(bId);
  if (!a || !b) return null;
  const active = scene.selectedSet.has(aId) && scene.selectedSet.has(bId);
  return { pair: [a, b], active };
}

function drawUnselectedAndCollectActiveEdges(
  view: CanvasView,
  scene: DrawSceneInput
): [TreeLayoutNode, TreeLayoutNode][] {
  const { ctx, scale, toScreenX, toScreenY } = view;
  ctx.lineWidth = Math.max(0.5, scale * 14);
  ctx.strokeStyle = "rgba(92, 80, 68, 0.28)";
  ctx.beginPath();
  const activeEdges: [TreeLayoutNode, TreeLayoutNode][] = [];
  for (const [aId, bId] of scene.layout.edges) {
    const classified = classifyEdgePair(aId, bId, scene);
    if (!classified) continue;
    if (classified.active) activeEdges.push(classified.pair);
    else {
      ctx.moveTo(toScreenX(classified.pair[0].x), toScreenY(classified.pair[0].y));
      ctx.lineTo(toScreenX(classified.pair[1].x), toScreenY(classified.pair[1].y));
    }
  }
  ctx.stroke();
  return activeEdges;
}

function edgeWeaponSet(
  edge: [TreeLayoutNode, TreeLayoutNode],
  setOfNode: Map<string, number>
): number {
  const sa = setOfNode.get(edge[0].id) ?? 0;
  const sb = setOfNode.get(edge[1].id) ?? 0;
  return Math.max(sa, sb);
}

function strokeWeaponSetEdgeGroup(
  view: CanvasView,
  edges: [TreeLayoutNode, TreeLayoutNode][],
  color: string,
  inactive: boolean
): void {
  const { ctx, scale, toScreenX, toScreenY } = view;
  ctx.save();
  ctx.shadowColor = color;
  ctx.shadowBlur = inactive ? 0 : 8;
  ctx.lineWidth = inactive ? Math.max(1.2, scale * 16) : Math.max(1.8, scale * 32);
  ctx.strokeStyle = color;
  ctx.beginPath();
  for (const [a, b] of edges) {
    ctx.moveTo(toScreenX(a.x), toScreenY(a.y));
    ctx.lineTo(toScreenX(b.x), toScreenY(b.y));
  }
  ctx.stroke();
  ctx.restore();
}

function drawActiveBuildEdges(
  view: CanvasView,
  activeEdges: [TreeLayoutNode, TreeLayoutNode][],
  setOfNode: Map<string, number>,
  activeWeaponSet: number
): void {
  WEAPON_SET_COLORS.forEach((color, set) => {
    const edges = activeEdges.filter((pair) => edgeWeaponSet(pair, setOfNode) === set);
    if (edges.length > 0) {
      strokeWeaponSetEdgeGroup(view, edges, color, set > 0 && set !== activeWeaponSet);
    }
  });
}

function endpointJoinsAction(
  id: string,
  action: "add" | "remove",
  scene: DrawSceneInput
): boolean {
  const pa = scene.planNodes.get(id)?.action;
  if (pa === action) return true;
  return !pa && scene.selectedSet.has(id);
}

function isPlanEdgeConnected(
  aId: string,
  bId: string,
  action: "add" | "remove",
  scene: DrawSceneInput
): boolean {
  const hasAction = scene.planNodes.get(aId)?.action === action || scene.planNodes.get(bId)?.action === action;
  if (!hasAction) return false;
  return endpointJoinsAction(aId, action, scene) && endpointJoinsAction(bId, action, scene);
}

function moveAndLineIfPresent(
  view: CanvasView,
  a: TreeLayoutNode | undefined,
  b: TreeLayoutNode | undefined
): void {
  if (!a || !b) return;
  view.ctx.moveTo(view.toScreenX(a.x), view.toScreenY(a.y));
  view.ctx.lineTo(view.toScreenX(b.x), view.toScreenY(b.y));
}

function strokePlanActionEdges(
  view: CanvasView,
  scene: DrawSceneInput,
  action: "add" | "remove"
): void {
  view.ctx.strokeStyle = HIGHLIGHT_COLORS[action].ring;
  view.ctx.beginPath();
  for (const [aId, bId] of scene.layout.edges) {
    if (isPlanEdgeConnected(aId, bId, action, scene)) {
      moveAndLineIfPresent(view, scene.nodeMap.get(aId), scene.nodeMap.get(bId));
    }
  }
  view.ctx.stroke();
}

function drawPlanEdges(view: CanvasView, scene: DrawSceneInput): void {
  if (scene.planNodes.size === 0) return;
  view.ctx.save();
  view.ctx.globalAlpha = scene.highlightedNode ? 0.35 : 1;
  view.ctx.lineWidth = Math.max(2.2, view.scale * 36);
  strokePlanActionEdges(view, scene, "remove");
  strokePlanActionEdges(view, scene, "add");
  view.ctx.restore();
}

function strokePathNodes(view: CanvasView, path: string[], nodeMap: Map<string, TreeLayoutNode>): void {
  view.ctx.beginPath();
  for (let i = 0; i < path.length - 1; i++) {
    moveAndLineIfPresent(view, nodeMap.get(path[i]), nodeMap.get(path[i + 1]));
  }
  view.ctx.stroke();
}

function drawShortestPathEdges(view: CanvasView, scene: DrawSceneInput): void {
  const path = scene.previewPath?.path;
  if (!path || path.length < 2) return;
  const { ctx, scale } = view;
  ctx.save();
  const action: PassiveNodeAction = scene.highlightedNode ? scene.highlightedNode.action : "add";
  const pathColors = HIGHLIGHT_COLORS[action];
  ctx.shadowColor = pathColors.glow;
  ctx.shadowBlur = 10;
  ctx.lineWidth = Math.max(2.2, scale * 36);
  ctx.strokeStyle = pathColors.ring;
  ctx.setLineDash([7, 5]);
  ctx.lineDashOffset = -scene.pulsePhase * 24;
  strokePathNodes(view, path, scene.nodeMap);
  ctx.restore();
}

function drawCenterEmblemRing(view: CanvasView): void {
  const { ctx, scale, toScreenX, toScreenY } = view;
  ctx.save();
  ctx.beginPath();
  ctx.arc(toScreenX(0), toScreenY(0), Math.max(18, 950 * scale), 0, Math.PI * 2);
  ctx.fillStyle = "rgba(20, 11, 12, 0.9)";
  ctx.fill();
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = "rgba(200, 155, 84, 0.55)";
  ctx.stroke();
  ctx.restore();
}

function fillAndStroke(
  ctx: CanvasRenderingContext2D,
  fill: string,
  stroke?: { color: string; width: number }
): void {
  ctx.fillStyle = fill;
  ctx.fill();
  if (stroke) {
    ctx.lineWidth = stroke.width;
    ctx.strokeStyle = stroke.color;
    ctx.stroke();
  }
}

const UNALLOCATED_NODE_PAINT: Record<
  string,
  { fill: string; stroke?: { color: string; width: number } }
> = {
  keystone: { fill: "#4d3519", stroke: { color: "#a67e3e", width: 1 } },
  notable: { fill: "#2b241d", stroke: { color: "#786349", width: 0.8 } },
};

function selectedNodeFill(set: number, nodeType: string): string {
  if (set > 0) return WEAPON_SET_COLORS[set];
  return nodeType === "keystone" ? "#ffdf85" : WEAPON_SET_COLORS[0];
}

function paintUnselectedTreeNode(
  ctx: CanvasRenderingContext2D,
  node: TreeLayoutNode,
  scene: DrawSceneInput
): void {
  if (scene.previewPathSet?.has(node.id)) {
    const action: PassiveNodeAction = scene.highlightedNode ? scene.highlightedNode.action : "add";
    const pathColors = HIGHLIGHT_COLORS[action];
    fillAndStroke(ctx, pathColors.ring, { color: pathColors.fill, width: 1.2 });
    return;
  }
  const preset = UNALLOCATED_NODE_PAINT[node.t];
  fillAndStroke(ctx, preset ? preset.fill : "rgba(120, 112, 106, 0.45)", preset?.stroke);
}

function isInactiveWeaponSetNode(set: number, activeWeaponSet: number): boolean {
  return set > 0 && set !== activeWeaponSet;
}

function paintSingleTreeNode(
  ctx: CanvasRenderingContext2D,
  node: TreeLayoutNode,
  scene: DrawSceneInput
): void {
  const set = scene.setOfNode.get(node.id) ?? 0;
  if (isInactiveWeaponSetNode(set, scene.activeWeaponSet)) {
    fillAndStroke(ctx, "#040406", { color: WEAPON_SET_COLORS[set], width: 1.6 });
  } else if (scene.selectedSet.has(node.id)) {
    fillAndStroke(ctx, selectedNodeFill(set, node.t), { color: "#ffffff", width: 1.2 });
  } else {
    paintUnselectedTreeNode(ctx, node, scene);
  }
}

function drawTreeNodes(view: CanvasView, scene: DrawSceneInput): void {
  const { ctx, scale, toScreenX, toScreenY } = view;
  const scaleFactor = Math.min(2.2, Math.max(0.85, scale * 28));
  for (const n of scene.layout.nodes) {
    const sx = toScreenX(n.x);
    const sy = toScreenY(n.y);
    if (!isInBounds(sx, sy, view, 20)) continue;
    const baseR = BASE_NODE_RADIUS[n.t] ?? 1.9;
    ctx.beginPath();
    ctx.arc(sx, sy, Math.max(baseR * scaleFactor, 1.5), 0, Math.PI * 2);
    paintSingleTreeNode(ctx, n, scene);
  }
}

function drawCrossMark(
  ctx: CanvasRenderingContext2D,
  coords: { sx: number; sy: number; d: number },
  style: { color: string; width: number }
): void {
  const { sx, sy, d } = coords;
  ctx.shadowBlur = 0;
  ctx.strokeStyle = style.color;
  ctx.lineWidth = style.width;
  ctx.beginPath();
  ctx.moveTo(sx - d, sy - d);
  ctx.lineTo(sx + d, sy + d);
  ctx.moveTo(sx + d, sy - d);
  ctx.lineTo(sx - d, sy + d);
  ctx.stroke();
}

function drawPlanBadgeGlyph(
  ctx: CanvasRenderingContext2D,
  coords: { sx: number; sy: number; r: number },
  entry: PassivePlanNode,
  action: "add" | "remove"
): void {
  if (action === "add") {
    ctx.fillStyle = "#022c22";
    ctx.font = `bold ${Math.round(coords.r * 1.35)}px sans-serif`;
    ctx.fillText(String(entry.step), coords.sx, coords.sy + 0.5);
  } else {
    drawCrossMark(ctx, { sx: coords.sx, sy: coords.sy, d: coords.r * 0.45 }, { color: "#450a0a", width: 2 });
  }
}

function drawSinglePlanBadge(
  view: CanvasView,
  node: TreeLayoutNode,
  entry: PassivePlanNode,
  action: "add" | "remove"
): void {
  const { ctx, scale, toScreenX, toScreenY } = view;
  const sx = toScreenX(node.x);
  const sy = toScreenY(node.y);
  if (!isInBounds(sx, sy, view, 20)) return;
  const r = Math.min(11, Math.max(6.5, scale * 130)) * (node.t === "small" ? 1 : 1.2);
  if (entry.weapon_set > 0) {
    ctx.beginPath();
    ctx.arc(sx, sy, r + 2.5, 0, Math.PI * 2);
    fillAndStroke(ctx, WEAPON_SET_COLORS[entry.weapon_set]);
  }
  ctx.beginPath();
  ctx.arc(sx, sy, r, 0, Math.PI * 2);
  fillAndStroke(ctx, HIGHLIGHT_COLORS[action].ring, { color: "#040406", width: 1 });
  drawPlanBadgeGlyph(ctx, { sx, sy, r }, entry, action);
}

function renderAllPlanBadgeItems(view: CanvasView, scene: DrawSceneInput): void {
  for (const [id, { entry, action }] of scene.planNodes) {
    const n = scene.nodeMap.get(id);
    if (n) drawSinglePlanBadge(view, n, entry, action);
  }
}

function drawPlanBadges(view: CanvasView, scene: DrawSceneInput): void {
  if (scene.planNodes.size === 0) return;
  view.ctx.save();
  view.ctx.globalAlpha = scene.highlightedNode ? 0.35 : 1;
  view.ctx.textAlign = "center";
  view.ctx.textBaseline = "middle";
  renderAllPlanBadgeItems(view, scene);
  view.ctx.restore();
}

function drawSingleBeacon(
  view: CanvasView,
  target: TreeLayoutNode,
  action: PassiveNodeAction,
  pulse: number
): void {
  const { ctx, scale, toScreenX, toScreenY } = view;
  const sx = toScreenX(target.x);
  const sy = toScreenY(target.y);
  if (!isInBounds(sx, sy, view, 30)) return;
  const palette = HIGHLIGHT_COLORS[action];
  const baseR = BASE_NODE_RADIUS[target.t] ?? 2.4;
  const r = Math.max(baseR * Math.min(1.6, Math.max(0.9, scale * 26)), 3.2);
  const outerAlpha = Math.max(0, 0.75 * (1 - pulse));

  ctx.beginPath();
  ctx.arc(sx, sy, r + 3 + pulse * 10, 0, Math.PI * 2);
  ctx.strokeStyle = `rgba(${palette.haloRgb}, ${outerAlpha.toFixed(3)})`;
  ctx.lineWidth = 1.6;
  ctx.shadowBlur = 0;
  ctx.stroke();

  ctx.beginPath();
  ctx.arc(sx, sy, r + 3.5, 0, Math.PI * 2);
  ctx.shadowColor = palette.glow;
  ctx.shadowBlur = 8;
  fillAndStroke(ctx, `rgba(${palette.haloRgb}, 0.18)`, { color: palette.ring, width: 1.5 });

  ctx.beginPath();
  ctx.arc(sx, sy, r, 0, Math.PI * 2);
  fillAndStroke(ctx, palette.fill, { color: "#ffffff", width: 1.2 });

  if (action === "remove") {
    drawCrossMark(ctx, { sx, sy, d: r * 0.55 }, { color: "#7f1d1d", width: 1.6 });
  }
}

function resolveHighlightTargets(hl: PassiveNodeHighlight): TreeLayoutNode[] {
  if (hl.nodes && hl.nodes.length > 0) return hl.nodes;
  return [hl.node];
}

function drawHighlightBeacons(view: CanvasView, scene: DrawSceneInput): void {
  const hl = scene.highlightedNode;
  if (!hl) return;
  const pulse = scene.pulsePhase % 1;
  view.ctx.save();
  for (const rawTarget of resolveHighlightTargets(hl)) {
    const target = scene.nodeMap.get(rawTarget.id) ?? rawTarget;
    drawSingleBeacon(view, target, hl.action, pulse);
  }
  view.ctx.restore();
}

export function renderTreeCanvas(canvas: HTMLCanvasElement, cam: CameraState, scene: DrawSceneInput): void {
  const view = prepareCanvasView(canvas, cam);
  if (!view) return;
  const activeEdges = drawUnselectedAndCollectActiveEdges(view, scene);
  drawActiveBuildEdges(view, activeEdges, scene.setOfNode, scene.activeWeaponSet);
  drawPlanEdges(view, scene);
  drawShortestPathEdges(view, scene);
  drawCenterEmblemRing(view);
  drawTreeNodes(view, scene);
  drawPlanBadges(view, scene);
  drawHighlightBeacons(view, scene);
}

async function fetchLayoutOrNull(
  characterClass: string,
  ascendancy: string,
  lang: string
): Promise<TreeLayoutData | null> {
  try {
    return await loadPassiveTreeLayout(characterClass, ascendancy, lang);
  } catch {
    return null;
  }
}

function useSyncExternalLayout(
  layoutData: TreeLayoutData | null | undefined,
  layout: TreeLayoutData | null,
  setLayout: (data: TreeLayoutData) => void,
  setLoading: (v: boolean) => void
): void {
  useEffect(() => {
    if (layoutData && layoutData !== layout) {
      setLayout(layoutData);
      setLoading(false);
    }
  }, [layoutData, layout, setLayout, setLoading]);
}

function useLoadMissingLayout(
  layout: TreeLayoutData | null,
  query: { characterClass: string; ascendancy: string; lang: string },
  setLayout: (data: TreeLayoutData) => void,
  setLoading: (v: boolean) => void
): void {
  useEffect(() => {
    if (layout) return;
    let cancelled = false;
    void fetchLayoutOrNull(query.characterClass, query.ascendancy, query.lang).then((data) => {
      if (cancelled) return;
      if (data) setLayout(data);
      setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [query.characterClass, query.ascendancy, query.lang, layout, setLayout, setLoading]);
}

export function useTreeLayoutLoader(
  characterClass: string,
  ascendancy: string,
  lang: string,
  layoutData?: TreeLayoutData | null
) {
  const cached = getCachedPassiveTreeLayout(characterClass, ascendancy, lang);
  const initialLayout = layoutData ? layoutData : cached;
  const [layout, setLayout] = useState<TreeLayoutData | null>(initialLayout);
  const [loading, setLoading] = useState(!initialLayout);
  useSyncExternalLayout(layoutData, layout, setLayout, setLoading);
  useLoadMissingLayout(layout, { characterClass, ascendancy, lang }, setLayout, setLoading);
  return { layout, loading };
}

function computeSelectedCentroid(selectedIds: string[], nodeMap: Map<string, TreeLayoutNode>): CameraState {
  let sx = 0;
  let sy = 0;
  let count = 0;
  for (const id of selectedIds) {
    const n = nodeMap.get(id);
    if (n) {
      sx += n.x;
      sy += n.y;
      count++;
    }
  }
  return count > 0 ? { x: sx / count, y: sy / count, scale: 0.048 } : { x: 0, y: 0, scale: 0.028 };
}

function computeHighlightCentroid(hl: PassiveNodeHighlight, nodeMap: Map<string, TreeLayoutNode>) {
  const targets = resolveHighlightTargets(hl);
  let sumX = 0;
  let sumY = 0;
  for (const raw of targets) {
    const n = nodeMap.get(raw.id) ?? raw;
    sumX += n.x;
    sumY += n.y;
  }
  return { x: sumX / targets.length, y: sumY / targets.length };
}

function runSmoothCameraTween(
  camRef: MutableRefObject<CameraState>,
  camAnimRef: MutableRefObject<number | null>,
  target: CameraState,
  callbacks: { draw: () => void; onDone?: () => void }
): void {
  const start = { ...camRef.current };
  const startTime = performance.now();
  const step = (now: number) => {
    const progress = Math.min(1, (now - startTime) / 260);
    const ease = 1 - Math.pow(1 - progress, 3);
    camRef.current = {
      x: start.x + (target.x - start.x) * ease,
      y: start.y + (target.y - start.y) * ease,
      scale: start.scale + (target.scale - start.scale) * ease,
    };
    callbacks.draw();
    if (progress < 1) camAnimRef.current = requestAnimationFrame(step);
    else {
      camAnimRef.current = null;
      callbacks.onDone?.();
    }
  };
  camAnimRef.current = requestAnimationFrame(step);
}

function computePlanBoundsCamera(
  canvas: HTMLCanvasElement | null,
  planNodes: PlanEntryMap,
  nodeMap: Map<string, TreeLayoutNode>
): CameraState | null {
  const nodes = Array.from(planNodes.keys()).flatMap((id) => nodeMap.get(id) ?? []);
  if (!canvas || nodes.length === 0) return null;
  const xs = nodes.map((n) => n.x);
  const ys = nodes.map((n) => n.y);
  const [left, right, top, bottom] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const fit = Math.min(canvas.clientWidth / (right - left + 1500), canvas.clientHeight / (bottom - top + 1500));
  return { x: (left + right) / 2, y: (top + bottom) / 2, scale: Math.min(0.09, Math.max(0.015, fit)) };
}

function startOrJumpCamera(
  target: CameraState,
  camRef: MutableRefObject<CameraState>,
  camAnimRef: MutableRefObject<number | null>,
  callbacks: { draw: () => void; onDone?: () => void }
): void {
  if (prefersReducedMotion()) {
    camRef.current = target;
    callbacks.draw();
    callbacks.onDone?.();
    return;
  }
  runSmoothCameraTween(camRef, camAnimRef, target, callbacks);
}

export function useCameraControls(opts: {
  camRef: MutableRefObject<CameraState>;
  canvasRef: RefObject<HTMLCanvasElement | null>;
  layout: TreeLayoutData | null;
  nodeMap: Map<string, TreeLayoutNode>;
  selectedIds: string[];
  planNodes: PlanEntryMap;
  draw: () => void;
}) {
  const { camRef, canvasRef, layout, nodeMap, selectedIds, planNodes, draw } = opts;
  const savedCamRef = useRef<CameraState | null>(null);
  const camAnimRef = useRef<number | null>(null);

  const stopCameraAnimation = useCallback(() => {
    if (camAnimRef.current != null) {
      cancelAnimationFrame(camAnimRef.current);
      camAnimRef.current = null;
    }
  }, []);

  const animateCameraTo = useCallback(
    (target: CameraState, onDone?: () => void) => {
      stopCameraAnimation();
      startOrJumpCamera(target, camRef, camAnimRef, { draw, onDone });
    },
    [camRef, draw, stopCameraAnimation]
  );

  const centerOnBuild = useCallback(() => {
    stopCameraAnimation();
    savedCamRef.current = null;
    if (!layout) return;
    camRef.current = computeSelectedCentroid(selectedIds, nodeMap);
    draw();
  }, [camRef, layout, nodeMap, selectedIds, draw, stopCameraAnimation]);

  const showPlan = useCallback(() => {
    const target = computePlanBoundsCamera(canvasRef.current, planNodes, nodeMap);
    if (!target) return false;
    savedCamRef.current = null;
    animateCameraTo(target);
    return true;
  }, [canvasRef, planNodes, nodeMap, animateCameraTo]);

  return { camRef, savedCamRef, stopCameraAnimation, animateCameraTo, centerOnBuild, showPlan };
}

function startPulseRafLoop(
  pulseAnimRef: MutableRefObject<number | null>,
  pulsePhaseRef: MutableRefObject<number>,
  draw: () => void
): void {
  let last = performance.now();
  const tick = (now: number) => {
    pulsePhaseRef.current = (pulsePhaseRef.current + ((now - last) / 1000) * 0.85) % 1000;
    last = now;
    draw();
    pulseAnimRef.current = requestAnimationFrame(tick);
  };
  pulseAnimRef.current = requestAnimationFrame(tick);
}

function cancelPulseAnimation(pulseAnimRef: MutableRefObject<number | null>): void {
  if (pulseAnimRef.current != null) {
    cancelAnimationFrame(pulseAnimRef.current);
    pulseAnimRef.current = null;
  }
}

function usePulseLoop(
  highlightedNode: PassiveNodeHighlight | null | undefined,
  layout: TreeLayoutData | null,
  pulsePhaseRef: MutableRefObject<number>,
  draw: () => void
): void {
  const pulseAnimRef = useRef<number | null>(null);
  useEffect(() => {
    const cancelPulse = () => cancelPulseAnimation(pulseAnimRef);
    if (!highlightedNode || !layout) {
      cancelPulse();
      draw();
      return;
    }
    if (prefersReducedMotion()) {
      pulsePhaseRef.current = 0.25;
      draw();
      return;
    }
    startPulseRafLoop(pulseAnimRef, pulsePhaseRef, draw);
    return cancelPulse;
  }, [highlightedNode, layout, pulsePhaseRef, draw]);
}

function saveOrClearPriorCamera(
  pinned: boolean | undefined,
  savedCamRef: MutableRefObject<CameraState | null>,
  currentCam: CameraState
): void {
  if (pinned) savedCamRef.current = null;
  else if (!savedCamRef.current) savedCamRef.current = { ...currentCam };
}

function useHighlightPanEffect(opts: {
  layout: TreeLayoutData | null;
  highlightedNode?: PassiveNodeHighlight | null;
  nodeMap: Map<string, TreeLayoutNode>;
  camera: ReturnType<typeof useCameraControls>;
  draw: () => void;
}): void {
  const { layout, highlightedNode, nodeMap, camera, draw } = opts;
  const { camRef, savedCamRef, animateCameraTo } = camera;
  useEffect(() => {
    if (!layout) return;
    if (highlightedNode) {
      const center = computeHighlightCentroid(highlightedNode, nodeMap);
      saveOrClearPriorCamera(highlightedNode.pinned, savedCamRef, camRef.current);
      animateCameraTo({ x: center.x, y: center.y, scale: Math.max(camRef.current.scale, 0.05) });
      return;
    }
    if (savedCamRef.current) {
      animateCameraTo(savedCamRef.current, () => {
        savedCamRef.current = null;
      });
      return;
    }
    draw();
  }, [highlightedNode, layout, nodeMap, animateCameraTo, camRef, savedCamRef, draw]);
}

function shouldReframePlan(
  plan: PassivePlan | null | undefined,
  prevPlan: PassivePlan | null,
  wasPinned: boolean
): boolean {
  if (!plan) return false;
  return prevPlan !== plan || wasPinned;
}

function applyPlanShowWhenReady(opts: {
  layout: TreeLayoutData | null;
  plan: PassivePlan | null | undefined;
  wasPinnedRef: MutableRefObject<boolean>;
  planShownRef: MutableRefObject<PassivePlan | null>;
  showPlan: () => boolean;
}): void {
  if (!opts.layout) return;
  const nextPlan = opts.plan ? opts.plan : null;
  if (shouldReframePlan(opts.plan, opts.planShownRef.current, opts.wasPinnedRef.current)) {
    opts.showPlan();
  }
  opts.planShownRef.current = nextPlan;
  opts.wasPinnedRef.current = false;
}

function usePlanAutoShowEffect(
  layout: TreeLayoutData | null,
  plan: PassivePlan | null | undefined,
  highlightedNode: PassiveNodeHighlight | null | undefined,
  showPlan: () => boolean
): void {
  const wasPinnedRef = useRef(false);
  const planShownRef = useRef<PassivePlan | null>(null);

  useEffect(() => {
    if (highlightedNode) {
      wasPinnedRef.current ||= Boolean(highlightedNode.pinned);
      return;
    }
    applyPlanShowWhenReady({ layout, plan, wasPinnedRef, planShownRef, showPlan });
  }, [plan, highlightedNode, layout, showPlan]);
}

function shouldAutoCenterBuild(
  layout: TreeLayoutData | null,
  gate: { highlightedNode?: PassiveNodeHighlight | null; plan?: PassivePlan | null }
): boolean {
  if (!layout) return false;
  return !gate.highlightedNode && !gate.plan;
}

export function useHighlightAndPlanEffects(opts: {
  layout: TreeLayoutData | null;
  selectedIds: string[];
  plan?: PassivePlan | null;
  highlightedNode?: PassiveNodeHighlight | null;
  nodeMap: Map<string, TreeLayoutNode>;
  camera: ReturnType<typeof useCameraControls>;
  pulsePhaseRef: MutableRefObject<number>;
  draw: () => void;
}) {
  const { layout, selectedIds, plan, highlightedNode, nodeMap, camera, pulsePhaseRef, draw } = opts;
  const { stopCameraAnimation, centerOnBuild, showPlan } = camera;
  usePlanAutoShowEffect(layout, plan, highlightedNode, showPlan);

  const centerGateRef = useRef({ highlightedNode, plan, centerOnBuild });
  centerGateRef.current = { highlightedNode, plan, centerOnBuild };

  useEffect(() => {
    const gate = centerGateRef.current;
    if (shouldAutoCenterBuild(layout, gate)) gate.centerOnBuild();
  }, [layout, selectedIds]);

  useHighlightPanEffect({ layout, highlightedNode, nodeMap, camera, draw });
  usePulseLoop(highlightedNode, layout, pulsePhaseRef, draw);
  useEffect(() => () => stopCameraAnimation(), [stopCameraAnimation]);
}

function createResizeObserverIfSupported(
  container: HTMLDivElement | null,
  callback: () => void
): ResizeObserver | null {
  if (!container || typeof ResizeObserver === "undefined") return null;
  const ro = new ResizeObserver(callback);
  ro.observe(container);
  return ro;
}

export function useCanvasResizeRedraw(
  containerRef: RefObject<HTMLDivElement | null>,
  draw: () => void
): void {
  useEffect(() => {
    let rafId: number | null = null;
    const scheduleDraw = () => {
      if (rafId != null) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        rafId = null;
        draw();
      });
    };
    window.addEventListener("resize", scheduleDraw);
    const ro = createResizeObserverIfSupported(containerRef.current, scheduleDraw);
    return () => {
      window.removeEventListener("resize", scheduleDraw);
      ro?.disconnect();
      if (rafId != null) cancelAnimationFrame(rafId);
    };
  }, [containerRef, draw]);
}

function findClosestNodeToWorldPoint(
  nodes: TreeLayoutNode[],
  wx: number,
  wy: number,
  maxRadiusSq: number
): TreeLayoutNode | null {
  let best: TreeLayoutNode | null = null;
  let bestDistSq = maxRadiusSq;
  for (const n of nodes) {
    const d2 = (n.x - wx) ** 2 + (n.y - wy) ** 2;
    if (d2 < bestDistSq) {
      bestDistSq = d2;
      best = n;
    }
  }
  return best;
}

function findNearestNodeAtPoint(
  canvas: HTMLCanvasElement | null,
  layout: TreeLayoutData | null,
  cam: CameraState,
  point: { clientX: number; clientY: number }
): { node: TreeLayoutNode; rect: DOMRect } | null {
  if (!canvas || !layout) return null;
  const rect = canvas.getBoundingClientRect();
  const wx = (point.clientX - rect.left - rect.width / 2) / cam.scale + cam.x;
  const wy = (point.clientY - rect.top - rect.height / 2) / cam.scale + cam.y;
  const best = findClosestNodeToWorldPoint(layout.nodes, wx, wy, (18 / cam.scale) ** 2);
  return best ? { node: best, rect } : null;
}

export interface HighlightBadgeSpec {
  label: string;
  border: string;
  pill: string;
  title: string;
}

const HIGHLIGHT_BADGE_THEMES: Record<
  PassiveNodeAction,
  { border: string; pill: string; title: string }
> = {
  remove: {
    border: "border-rose-500/60",
    pill: "bg-rose-500/20 text-rose-200 border border-rose-400/40",
    title: "text-rose-200",
  },
  add: {
    border: "border-emerald-500/60",
    pill: "bg-emerald-500/20 text-emerald-200 border border-emerald-400/40",
    title: "text-emerald-200",
  },
  neutral: {
    border: "border-slate-400/50",
    pill: "bg-slate-400/15 text-slate-200 border border-slate-400/40",
    title: "text-slate-100",
  },
  allocated: {
    border: "border-[#dfba78]/65",
    pill: "bg-[#dfba78]/15 text-[#f3dca4] border border-[#dfba78]/40",
    title: "text-[#f3dca4]",
  },
};

function pointsUnitLabel(points: number, t: ReturnType<typeof useI18n>["t"]): string {
  return points === 1 ? t("tree.pt_one") : t("tree.pt_many");
}

function formatAddOrNeutralBadge(
  action: "add" | "neutral",
  previewPath: { points: number } | null,
  t: ReturnType<typeof useI18n>["t"]
): string {
  if (action === "add") {
    if (!previewPath) return t("tree.suggested_add");
    return t("tree.suggested_add_pts", { pts: previewPath.points, unit: pointsUnitLabel(previewPath.points, t) });
  }
  const suffix = previewPath ? ` (+${previewPath.points} ${pointsUnitLabel(previewPath.points, t)})` : "";
  return `${t("tree.not_allocated")}${suffix}`;
}

function formatRemoveOrAllocatedBadge(
  highlightedNode: PassiveNodeHighlight,
  t: ReturnType<typeof useI18n>["t"]
): string {
  const matchCount = highlightedNode.nodes?.length ?? 1;
  const countTag = matchCount > 1 ? ` ${t("tree.nodes_count", { count: matchCount })}` : "";
  const key = highlightedNode.action === "remove" ? "tree.suggested_remove" : "tree.allocated";
  return `${t(key)}${countTag}`;
}

export function buildHighlightBadgeSpec(
  highlightedNode: PassiveNodeHighlight | null | undefined,
  previewPath: { points: number } | null,
  t: ReturnType<typeof useI18n>["t"]
): HighlightBadgeSpec | null {
  if (!highlightedNode) return null;
  const theme = HIGHLIGHT_BADGE_THEMES[highlightedNode.action];
  const isUnallocated = highlightedNode.action === "add" || highlightedNode.action === "neutral";
  const label = isUnallocated
    ? formatAddOrNeutralBadge(highlightedNode.action, previewPath, t)
    : formatRemoveOrAllocatedBadge(highlightedNode, t);
  return { ...theme, label };
}

function passiveSubtitleForType(nodeType: TreeLayoutNode["t"]): string {
  if (nodeType === "keystone") return "Keystone";
  return nodeType === "notable" ? "Notable" : "Passive Node";
}

function useNonPassiveWheelListener(
  canvasRef: RefObject<HTMLCanvasElement | null>,
  handleWheel: (e: WheelEvent) => void
): void {
  const handleWheelRef = useRef(handleWheel);
  useEffect(() => {
    handleWheelRef.current = handleWheel;
  });
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => handleWheelRef.current(e);
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [canvasRef]);
}

function zoomCameraAroundPointer(canvas: HTMLCanvasElement, cam: CameraState, e: WheelEvent): CameraState {
  const rect = canvas.getBoundingClientRect();
  const dx = e.clientX - rect.left - rect.width / 2;
  const dy = e.clientY - rect.top - rect.height / 2;
  const next = Math.min(0.25, Math.max(0.015, cam.scale * (e.deltaY < 0 ? 1.18 : 0.85)));
  return { x: cam.x + dx / cam.scale - dx / next, y: cam.y + dy / cam.scale - dy / next, scale: next };
}

function handleTreeNodeClick(
  hit: TreeLayoutNode | undefined,
  isPinned: boolean,
  onSelectElement: (el: AttachedBuildElement) => void,
  onClearHighlight?: () => void
): void {
  if (hit && hit.n) {
    onSelectElement({
      kind: "passive",
      name: hit.n,
      subtitle: passiveSubtitleForType(hit.t),
      data: { id: hit.id, name: hit.n, type: hit.t, stats: hit.s },
    });
  } else if (isPinned) {
    onClearHighlight?.();
  }
}

function hasDraggedBeyondDeadzone(prevMoved: boolean, dx: number, dy: number): boolean {
  if (prevMoved) return true;
  return Math.abs(dx) > 2 || Math.abs(dy) > 2;
}

function panCameraDuringDrag(
  dragRef: MutableRefObject<{ active: boolean; lastX: number; lastY: number; moved: boolean }>,
  camRef: MutableRefObject<CameraState>,
  clientX: number,
  clientY: number
): void {
  const dx = clientX - dragRef.current.lastX;
  const dy = clientY - dragRef.current.lastY;
  const moved = hasDraggedBeyondDeadzone(dragRef.current.moved, dx, dy);
  camRef.current.x -= dx / camRef.current.scale;
  camRef.current.y -= dy / camRef.current.scale;
  dragRef.current = { active: true, lastX: clientX, lastY: clientY, moved };
}

function nextHoverStateForHit(
  hit: { node: TreeLayoutNode; rect: DOMRect } | null,
  clientX: number,
  clientY: number,
  prev: { node: TreeLayoutNode; screenX: number; screenY: number } | null
) {
  if (hit?.node.n) {
    return { node: hit.node, screenX: clientX - hit.rect.left, screenY: clientY - hit.rect.top };
  }
  return prev ? null : prev;
}

function handleCanvasWheelZoom(
  e: WheelEvent,
  opts: {
    canvasRef: RefObject<HTMLCanvasElement | null>;
    camera: ReturnType<typeof useCameraControls>;
    dragRef: MutableRefObject<{ active: boolean; lastX: number; lastY: number; moved: boolean }>;
    draw: () => void;
    updateHover: (clientX: number, clientY: number) => void;
  }
): void {
  e.preventDefault();
  const canvas = opts.canvasRef.current;
  if (!canvas || e.deltaY === 0) return;
  opts.camera.stopCameraAnimation();
  opts.camera.savedCamRef.current = null;
  opts.camera.camRef.current = zoomCameraAroundPointer(canvas, opts.camera.camRef.current, e);
  opts.draw();
  if (!opts.dragRef.current.active) opts.updateHover(e.clientX, e.clientY);
}

function handleCanvasMouseUp(
  e: React.MouseEvent,
  opts: {
    canvasRef: RefObject<HTMLCanvasElement | null>;
    layout: TreeLayoutData | null;
    camera: ReturnType<typeof useCameraControls>;
    dragRef: MutableRefObject<{ active: boolean; lastX: number; lastY: number; moved: boolean }>;
    highlightedNode?: PassiveNodeHighlight | null;
    onClearHighlight?: () => void;
    onSelectElement: (el: AttachedBuildElement) => void;
  }
): void {
  const wasMoved = opts.dragRef.current.moved;
  opts.dragRef.current.active = false;
  if (wasMoved) return;
  const hit = findNearestNodeAtPoint(opts.canvasRef.current, opts.layout, opts.camera.camRef.current, e);
  handleTreeNodeClick(hit?.node, Boolean(opts.highlightedNode?.pinned), opts.onSelectElement, opts.onClearHighlight);
}

export function useCanvasPointerHandlers(opts: {
  canvasRef: RefObject<HTMLCanvasElement | null>;
  layout: TreeLayoutData | null;
  camera: ReturnType<typeof useCameraControls>;
  draw: () => void;
  highlightedNode?: PassiveNodeHighlight | null;
  onClearHighlight?: () => void;
  onSelectElement: (el: AttachedBuildElement) => void;
}) {
  const { canvasRef, layout, camera, draw, highlightedNode, onClearHighlight, onSelectElement } = opts;
  const [hovered, setHovered] = useState<{ node: TreeLayoutNode; screenX: number; screenY: number } | null>(null);
  const dragRef = useRef({ active: false, lastX: 0, lastY: 0, moved: false });

  const updateHover = (clientX: number, clientY: number) => {
    const hit = findNearestNodeAtPoint(canvasRef.current, layout, camera.camRef.current, { clientX, clientY });
    setHovered((prev) => nextHoverStateForHit(hit, clientX, clientY, prev));
  };

  useNonPassiveWheelListener(canvasRef, (e: WheelEvent) => {
    handleCanvasWheelZoom(e, { canvasRef, camera, dragRef, draw, updateHover });
  });

  const onMouseDown = (e: React.MouseEvent) => {
    camera.stopCameraAnimation();
    camera.savedCamRef.current = null;
    dragRef.current = { active: true, lastX: e.clientX, lastY: e.clientY, moved: false };
  };

  const onMouseMove = (e: React.MouseEvent) => {
    if (!dragRef.current.active) return updateHover(e.clientX, e.clientY);
    panCameraDuringDrag(dragRef, camera.camRef, e.clientX, e.clientY);
    draw();
  };

  const onMouseUp = (e: React.MouseEvent) => {
    handleCanvasMouseUp(e, {
      canvasRef,
      layout,
      camera,
      dragRef,
      highlightedNode,
      onClearHighlight,
      onSelectElement,
    });
  };

  return {
    hovered,
    dragRef,
    setHovered,
    onMouseDown,
    onMouseMove,
    onMouseUp,
  };
}

function buildWeaponSetNodeMap(weaponSetNodes?: Record<string, string[]>): Map<string, number> {
  const map = new Map<string, number>();
  for (const [set, ids] of Object.entries(weaponSetNodes ?? {})) {
    for (const id of ids) map.set(id, Number(set));
  }
  return map;
}

function collectSortedUsedSets(setOfNode: Map<string, number>, plan?: PassivePlan | null): number[] {
  const planSets = [...(plan?.add ?? []), ...(plan?.remove ?? [])].map((n) => n.weapon_set);
  return Array.from(new Set([...setOfNode.values(), ...planSets]))
    .filter((set) => set > 0)
    .sort();
}

function addPlanNodesWithAction(
  map: PlanEntryMap,
  entries: PassivePlanNode[],
  action: "add" | "remove"
): void {
  for (const entry of entries) map.set(entry.id, { entry, action });
}

function buildPlanEntriesMap(plan?: PassivePlan | null): PlanEntryMap {
  const map: PlanEntryMap = new Map();
  if (!plan) return map;
  addPlanNodesWithAction(map, plan.remove, "remove");
  addPlanNodesWithAction(map, plan.add, "add");
  return map;
}

function isPathableHighlight(hl: PassiveNodeHighlight | null | undefined): hl is PassiveNodeHighlight {
  if (!hl) return false;
  return hl.action === "add" || hl.action === "neutral";
}

function resolveShortestPreviewPath(
  highlightedNode: PassiveNodeHighlight | null | undefined,
  adj: Map<string, string[]>,
  selectedSet: Set<string>
) {
  if (!isPathableHighlight(highlightedNode) || selectedSet.size === 0) return null;
  return findShortestPathToNode(adj, selectedSet, highlightedNode.node.id);
}

export function useDerivedTreeData(opts: {
  layout: TreeLayoutData | null;
  selectedIds: string[];
  weaponSetNodes?: Record<string, string[]>;
  plan?: PassivePlan | null;
  highlightedNode?: PassiveNodeHighlight | null;
}) {
  const { layout, selectedIds, weaponSetNodes, plan, highlightedNode } = opts;
  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const { nodeMap, adj } = useMemo(() => buildGraphIndex(layout), [layout]);
  const setOfNode = useMemo(() => buildWeaponSetNodeMap(weaponSetNodes), [weaponSetNodes]);
  const usedSets = useMemo(() => collectSortedUsedSets(setOfNode, plan), [setOfNode, plan]);
  const planNodes = useMemo(() => buildPlanEntriesMap(plan), [plan]);
  const previewPath = useMemo(
    () => resolveShortestPreviewPath(highlightedNode, adj, selectedSet),
    [highlightedNode, adj, selectedSet]
  );
  const previewPathSet = useMemo(() => (previewPath ? new Set(previewPath.path) : null), [previewPath]);

  return { selectedSet, nodeMap, setOfNode, usedSets, planNodes, previewPath, previewPathSet };
}
