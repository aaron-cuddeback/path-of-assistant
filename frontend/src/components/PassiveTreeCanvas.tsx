"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Crosshair, Loader2, Minus, Plus, X } from "lucide-react";
import {
  AttachedBuildElement,
  PassivePlan,
  PassivePlanNode,
  TreeLayoutData,
  TreeLayoutNode,
} from "@/lib/api";
import {
  WEAPON_SET_COLORS,
  type PassiveNodeAction,
  type PassiveNodeHighlight,
  findShortestPathToNode,
  getCachedPassiveTreeLayout,
  loadPassiveTreeLayout,
} from "@/lib/passiveTreeLookup";
import { useI18n } from "@/lib/i18n";

const HIGHLIGHT_COLORS: Record<PassiveNodeAction, { ring: string; fill: string; glow: string; haloRgb: string }> = {
  remove: { ring: "#f87171", fill: "#fecaca", glow: "rgba(248, 113, 113, 0.85)", haloRgb: "248, 113, 113" },
  add: { ring: "#34d399", fill: "#a7f3d0", glow: "rgba(52, 211, 153, 0.85)", haloRgb: "52, 211, 153" },
  allocated: { ring: "#fbbf24", fill: "#fef08a", glow: "rgba(251, 191, 36, 0.85)", haloRgb: "251, 191, 36" },
  neutral: { ring: "#cbd5e1", fill: "#e2e8f0", glow: "rgba(203, 213, 225, 0.7)", haloRgb: "203, 213, 225" },
};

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
  const { lang, t, ts } = useI18n();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const initialLayout =
    layoutData ?? getCachedPassiveTreeLayout(characterClass, ascendancy, lang);
  const [layout, setLayout] = useState<TreeLayoutData | null>(initialLayout);
  const [loading, setLoading] = useState(!initialLayout);
  const [hovered, setHovered] = useState<{
    node: TreeLayoutNode;
    screenX: number;
    screenY: number;
  } | null>(null);

  // Sync if parent passes layoutData after initial mount
  useEffect(() => {
    if (layoutData && layoutData !== layout) {
      setLayout(layoutData);
      setLoading(false);
    }
  }, [layoutData, layout]);

  // Camera transform: world -> screen: sx = (wx - cam.x) * cam.scale + W/2
  const camRef = useRef({ x: 0, y: 0, scale: 0.032 });
  const savedCamRef = useRef<{ x: number; y: number; scale: number } | null>(null);
  const camAnimRef = useRef<number | null>(null);
  const pulseAnimRef = useRef<number | null>(null);
  const pulsePhaseRef = useRef<number>(0);

  const dragRef = useRef<{ active: boolean; lastX: number; lastY: number; moved: boolean }>({
    active: false,
    lastX: 0,
    lastY: 0,
    moved: false,
  });

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);

  const { nodeMap, adj } = useMemo(() => {
    const map = new Map<string, TreeLayoutNode>();
    const adjacency = new Map<string, string[]>();
    if (layout) {
      for (const n of layout.nodes) map.set(n.id, n);
      for (const [a, b] of layout.edges) {
        let la = adjacency.get(a);
        if (!la) {
          la = [];
          adjacency.set(a, la);
        }
        la.push(b);
        let lb = adjacency.get(b);
        if (!lb) {
          lb = [];
          adjacency.set(b, lb);
        }
        lb.push(a);
      }
    }
    return { nodeMap: map, adj: adjacency };
  }, [layout]);

  const setOfNode = useMemo(() => {
    const map = new Map<string, number>();
    for (const [set, ids] of Object.entries(weaponSetNodes ?? {})) {
      for (const id of ids) map.set(id, Number(set));
    }
    return map;
  }, [weaponSetNodes]);
  const usedSets = useMemo(
    () =>
      Array.from(
        new Set([...setOfNode.values(), ...[...(plan?.add ?? []), ...(plan?.remove ?? [])].map((n) => n.weapon_set)])
      )
        .filter((set) => set > 0)
        .sort(),
    [setOfNode, plan]
  );

  const planNodes = useMemo(() => {
    const map = new Map<string, { entry: PassivePlanNode; action: "add" | "remove" }>();
    for (const entry of plan?.remove ?? []) map.set(entry.id, { entry, action: "remove" });
    for (const entry of plan?.add ?? []) map.set(entry.id, { entry, action: "add" });
    return map;
  }, [plan]);

  const previewPath = useMemo(() => {
    if (!highlightedNode || !["add", "neutral"].includes(highlightedNode.action)) return null;
    if (selectedSet.size === 0) return null;
    return findShortestPathToNode(adj, selectedSet, highlightedNode.node.id);
  }, [highlightedNode, adj, selectedSet]);

  const previewPathSet = useMemo(() => {
    if (!previewPath) return null;
    return new Set(previewPath.path);
  }, [previewPath]);

  useEffect(() => {
    if (layout) return;
    let cancelled = false;
    (async () => {
      try {
        const data = await loadPassiveTreeLayout(characterClass, ascendancy, lang);
        if (cancelled) return;
        setLayout(data);
      } catch {
        // The tree stays empty; opening the tab again retries
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [characterClass, ascendancy, lang, layout]);

  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas || !layout) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (width === 0 || height === 0) return;
    if (
      canvas.width !== Math.floor(width * dpr) ||
      canvas.height !== Math.floor(height * dpr)
    ) {
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
    }

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#040406";
    ctx.fillRect(0, 0, width, height);

    const { x: cx, y: cy, scale } = camRef.current;
    const toScreenX = (wx: number) => (wx - cx) * scale + width / 2;
    const toScreenY = (wy: number) => (wy - cy) * scale + height / 2;

    // 1. Draw unselected edges
    ctx.lineWidth = Math.max(0.5, scale * 14);
    ctx.strokeStyle = "rgba(92, 80, 68, 0.28)";
    ctx.beginPath();
    const activeEdges: [TreeLayoutNode, TreeLayoutNode][] = [];
    for (const [aId, bId] of layout.edges) {
      const a = nodeMap.get(aId);
      const b = nodeMap.get(bId);
      if (!a || !b) continue;
      if (selectedSet.has(aId) && selectedSet.has(bId)) {
        activeEdges.push([a, b]);
        continue;
      }
      ctx.moveTo(toScreenX(a.x), toScreenY(a.y));
      ctx.lineTo(toScreenX(b.x), toScreenY(b.y));
    }
    ctx.stroke();

    // 2. Draw highlighted build path edges (glowing, gold or the weapon set's colour)
    WEAPON_SET_COLORS.forEach((color, set) => {
      const edges = activeEdges.filter(([a, b]) => Math.max(setOfNode.get(a.id) ?? 0, setOfNode.get(b.id) ?? 0) === set);
      if (edges.length === 0) return;
      ctx.save();
      const inactive = set > 0 && set !== activeWeaponSet;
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
    });

    // 2a. The respec result: connections that go (red) and that come (green)
    if (planNodes.size > 0) {
      ctx.save();
      ctx.globalAlpha = highlightedNode ? 0.35 : 1;
      ctx.lineWidth = Math.max(2.2, scale * 36);
      for (const action of ["remove", "add"] as const) {
        ctx.strokeStyle = HIGHLIGHT_COLORS[action].ring;
        ctx.beginPath();
        for (const [aId, bId] of layout.edges) {
          const pa = planNodes.get(aId)?.action;
          const pb = planNodes.get(bId)?.action;
          if (pa !== action && pb !== action) continue;
          // The other end is part of the same change or stays allocated
          const joins = (id: string, own?: string) => own === action || (!own && selectedSet.has(id));
          if (!joins(aId, pa) || !joins(bId, pb)) continue;
          const a = nodeMap.get(aId);
          const b = nodeMap.get(bId);
          if (!a || !b) continue;
          ctx.moveTo(toScreenX(a.x), toScreenY(a.y));
          ctx.lineTo(toScreenX(b.x), toScreenY(b.y));
        }
        ctx.stroke();
      }
      ctx.restore();
    }

    // 2b. Draw shortest-path preview edges for suggested add node (glowing dashed emerald)
    if (previewPath && previewPath.path.length >= 2) {
      ctx.save();
      const pathColors = HIGHLIGHT_COLORS[highlightedNode?.action ?? "add"];
      ctx.shadowColor = pathColors.glow;
      ctx.shadowBlur = 10;
      ctx.lineWidth = Math.max(2.2, scale * 36);
      ctx.strokeStyle = pathColors.ring;
      ctx.setLineDash([7, 5]);
      ctx.lineDashOffset = -pulsePhaseRef.current * 24;
      ctx.beginPath();
      for (let i = 0; i < previewPath.path.length - 1; i++) {
        const a = nodeMap.get(previewPath.path[i]);
        const b = nodeMap.get(previewPath.path[i + 1]);
        if (!a || !b) continue;
        ctx.moveTo(toScreenX(a.x), toScreenY(a.y));
        ctx.lineTo(toScreenX(b.x), toScreenY(b.y));
      }
      ctx.stroke();
      ctx.restore();
    }

    // 3. Draw center PoE emblem ring
    const centerSx = toScreenX(0);
    const centerSy = toScreenY(0);
    const ringR = Math.max(18, 950 * scale);
    ctx.save();
    ctx.beginPath();
    ctx.arc(centerSx, centerSy, ringR, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(20, 11, 12, 0.9)";
    ctx.fill();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = "rgba(200, 155, 84, 0.55)";
    ctx.stroke();
    ctx.restore();

    // 4. Draw nodes
    for (const n of layout.nodes) {
      const sx = toScreenX(n.x);
      const sy = toScreenY(n.y);
      if (sx < -20 || sx > width + 20 || sy < -20 || sy > height + 20) continue;

      const isSel = selectedSet.has(n.id);
      const isOnPreviewPath = Boolean(previewPathSet?.has(n.id) && !isSel);
      let radius = 1.9;
      if (n.t === "keystone") radius = 5.4;
      else if (n.t === "notable") radius = 3.6;
      else if (n.t === "jewel") radius = 3.8;
      else if (n.t === "start") radius = 5.0;

      const r = Math.max(radius * Math.min(2.2, Math.max(0.85, scale * 28)), 1.5);

      ctx.beginPath();
      ctx.arc(sx, sy, r, 0, Math.PI * 2);

      const set = setOfNode.get(n.id) ?? 0;
      if (set > 0 && set !== activeWeaponSet) {
        ctx.fillStyle = "#040406";
        ctx.fill();
        ctx.lineWidth = 1.6;
        ctx.strokeStyle = WEAPON_SET_COLORS[set];
        ctx.stroke();
      } else if (isSel) {
        ctx.fillStyle = set > 0 ? WEAPON_SET_COLORS[set] : n.t === "keystone" ? "#ffdf85" : WEAPON_SET_COLORS[0];
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
      } else if (isOnPreviewPath) {
        const pathColors = HIGHLIGHT_COLORS[highlightedNode?.action ?? "add"];
        ctx.fillStyle = pathColors.ring;
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = pathColors.fill;
        ctx.stroke();
      } else if (n.t === "keystone") {
        ctx.fillStyle = "#4d3519";
        ctx.fill();
        ctx.lineWidth = 1;
        ctx.strokeStyle = "#a67e3e";
        ctx.stroke();
      } else if (n.t === "notable") {
        ctx.fillStyle = "#2b241d";
        ctx.fill();
        ctx.lineWidth = 0.8;
        ctx.strokeStyle = "#786349";
        ctx.stroke();
      } else {
        ctx.fillStyle = "rgba(120, 112, 106, 0.45)";
        ctx.fill();
      }
    }

    // 4b. The respec result: a red cross to refund, a green number to take, ringed in the weapon set's colour
    if (planNodes.size > 0) {
      ctx.save();
      ctx.globalAlpha = highlightedNode ? 0.35 : 1;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      for (const [id, { entry, action }] of planNodes) {
        const n = nodeMap.get(id);
        if (!n) continue;
        const sx = toScreenX(n.x);
        const sy = toScreenY(n.y);
        if (sx < -20 || sx > width + 20 || sy < -20 || sy > height + 20) continue;
        const colors = HIGHLIGHT_COLORS[action];
        const r = Math.min(11, Math.max(6.5, scale * 130)) * (n.t === "small" ? 1 : 1.2);
        if (entry.weapon_set > 0) {
          ctx.beginPath();
          ctx.arc(sx, sy, r + 2.5, 0, Math.PI * 2);
          ctx.fillStyle = WEAPON_SET_COLORS[entry.weapon_set];
          ctx.fill();
        }
        ctx.beginPath();
        ctx.arc(sx, sy, r, 0, Math.PI * 2);
        ctx.fillStyle = colors.ring;
        ctx.fill();
        ctx.lineWidth = 1;
        ctx.strokeStyle = "#040406";
        ctx.stroke();
        if (action === "add") {
          ctx.fillStyle = "#022c22";
          ctx.font = `bold ${Math.round(r * 1.35)}px sans-serif`;
          ctx.fillText(String(entry.step), sx, sy + 0.5);
        } else {
          const d = r * 0.45;
          ctx.strokeStyle = "#450a0a";
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.moveTo(sx - d, sy - d);
          ctx.lineTo(sx + d, sy + d);
          ctx.moveTo(sx + d, sy - d);
          ctx.lineTo(sx - d, sy + d);
          ctx.stroke();
        }
      }
      ctx.restore();
    }

    // 5. Draw live highlighted node beacon(s) (from hovering/clicking a chat node link)
    if (highlightedNode) {
      const targets =
        highlightedNode.nodes && highlightedNode.nodes.length > 0
          ? highlightedNode.nodes
          : [highlightedNode.node];
      const pulse = pulsePhaseRef.current % 1;

      const palette = HIGHLIGHT_COLORS[highlightedNode.action];

      ctx.save();
      for (const rawTarget of targets) {
        const target = nodeMap.get(rawTarget.id) ?? rawTarget;
        const sx = toScreenX(target.x);
        const sy = toScreenY(target.y);
        if (sx < -30 || sx > width + 30 || sy < -30 || sy > height + 30) continue;

        let baseR = 2.4;
        if (target.t === "keystone") baseR = 5.4;
        else if (target.t === "notable") baseR = 3.6;
        else if (target.t === "jewel") baseR = 3.8;
        const r = Math.max(baseR * Math.min(1.6, Math.max(0.9, scale * 26)), 3.2);

        // Subtle expanding pulse wave
        const outerR = r + 3 + pulse * 10;
        const outerAlpha = Math.max(0, 0.75 * (1 - pulse));
        ctx.beginPath();
        ctx.arc(sx, sy, outerR, 0, Math.PI * 2);
        ctx.strokeStyle = `rgba(${palette.haloRgb}, ${outerAlpha.toFixed(3)})`;
        ctx.lineWidth = 1.6;
        ctx.shadowBlur = 0;
        ctx.stroke();

        // Tight steady halo ring
        ctx.beginPath();
        ctx.arc(sx, sy, r + 3.5, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(${palette.haloRgb}, 0.18)`;
        ctx.fill();
        ctx.strokeStyle = palette.ring;
        ctx.lineWidth = 1.5;
        ctx.shadowColor = palette.glow;
        ctx.shadowBlur = 8;
        ctx.stroke();

        // Highlighted target node core
        ctx.beginPath();
        ctx.arc(sx, sy, r, 0, Math.PI * 2);
        ctx.fillStyle = palette.fill;
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();

        // Crisp X mark for suggested remove
        if (highlightedNode.action === "remove") {
          const d = r * 0.55;
          ctx.shadowBlur = 0;
          ctx.strokeStyle = "#7f1d1d";
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          ctx.moveTo(sx - d, sy - d);
          ctx.lineTo(sx + d, sy + d);
          ctx.moveTo(sx + d, sy - d);
          ctx.lineTo(sx - d, sy + d);
          ctx.stroke();
        }
      }
      ctx.restore();
    }
  }, [layout, nodeMap, selectedSet, setOfNode, activeWeaponSet, planNodes, highlightedNode, previewPath, previewPathSet]);

  const stopCameraAnimation = useCallback(() => {
    if (camAnimRef.current != null) {
      cancelAnimationFrame(camAnimRef.current);
      camAnimRef.current = null;
    }
  }, []);

  const animateCameraTo = useCallback(
    (targetX: number, targetY: number, targetScale: number, onDone?: () => void) => {
      stopCameraAnimation();
      const prefersReduced =
        typeof window !== "undefined" &&
        window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      if (prefersReduced) {
        camRef.current = { x: targetX, y: targetY, scale: targetScale };
        draw();
        onDone?.();
        return;
      }

      const start = { ...camRef.current };
      const startTime = performance.now();
      const duration = 260;

      const step = (now: number) => {
        const t = Math.min(1, (now - startTime) / duration);
        const ease = 1 - Math.pow(1 - t, 3);
        camRef.current = {
          x: start.x + (targetX - start.x) * ease,
          y: start.y + (targetY - start.y) * ease,
          scale: start.scale + (targetScale - start.scale) * ease,
        };
        draw();
        if (t < 1) {
          camAnimRef.current = requestAnimationFrame(step);
        } else {
          camAnimRef.current = null;
          onDone?.();
        }
      };

      camAnimRef.current = requestAnimationFrame(step);
    },
    [draw, stopCameraAnimation]
  );

  const centerOnBuild = useCallback(() => {
    stopCameraAnimation();
    savedCamRef.current = null;
    if (!layout) return;
    if (selectedIds.length > 0) {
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
      if (count > 0) {
        camRef.current = { x: sx / count, y: sy / count, scale: 0.048 };
        draw();
        return;
      }
    }
    camRef.current = { x: 0, y: 0, scale: 0.028 };
    draw();
  }, [layout, nodeMap, selectedIds, draw, stopCameraAnimation]);

  /** Show all of the respec result; false when there is none. */
  const showPlan = useCallback(() => {
    const canvas = canvasRef.current;
    const nodes = Array.from(planNodes.keys()).flatMap((id) => nodeMap.get(id) ?? []);
    if (!canvas || nodes.length === 0) return false;
    const xs = nodes.map((n) => n.x);
    const ys = nodes.map((n) => n.y);
    const [left, right, top, bottom] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
    const fit = Math.min(
      canvas.clientWidth / (right - left + 1500),
      canvas.clientHeight / (bottom - top + 1500)
    );
    savedCamRef.current = null;
    animateCameraTo((left + right) / 2, (top + bottom) / 2, Math.min(0.09, Math.max(0.015, fit)));
    return true;
  }, [planNodes, nodeMap, animateCameraTo]);

  // A new result comes into view, and again after a pinned chat link that covered it is closed
  const wasPinned = useRef(false);
  const planShownRef = useRef<PassivePlan | null>(null);
  useEffect(() => {
    if (highlightedNode) {
      wasPinned.current ||= Boolean(highlightedNode.pinned);
      return;
    }
    const isNew = planShownRef.current !== (plan ?? null);
    if (layout && plan && (isNew || wasPinned.current)) showPlan();
    if (layout) planShownRef.current = plan ?? null;
    wasPinned.current = false;
  }, [plan, highlightedNode, layout, showPlan]);

  // Center on build when layout or selectedIds first load (unless something else is shown already)
  useEffect(() => {
    if (layout && !highlightedNode && !plan) {
      centerOnBuild();
    }
    // Only re-center when layout or selectedIds change, not when highlightedNode clears
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout, selectedIds]);

  // Smoothly pan to highlightedNode(s) on hover/click, and glide back when hover ends
  useEffect(() => {
    if (!layout) return;
    if (highlightedNode) {
      const targets =
        highlightedNode.nodes && highlightedNode.nodes.length > 0
          ? highlightedNode.nodes
          : [highlightedNode.node];
      let sumX = 0;
      let sumY = 0;
      let count = 0;
      for (const raw of targets) {
        const t = nodeMap.get(raw.id) ?? raw;
        sumX += t.x;
        sumY += t.y;
        count++;
      }
      const cx = count > 0 ? sumX / count : highlightedNode.node.x;
      const cy = count > 0 ? sumY / count : highlightedNode.node.y;
      if (highlightedNode.pinned) {
        savedCamRef.current = null;
      } else if (!savedCamRef.current) {
        savedCamRef.current = { ...camRef.current };
      }
      const targetScale = Math.max(camRef.current.scale, 0.05);
      animateCameraTo(cx, cy, targetScale);
    } else if (savedCamRef.current) {
      // Forgotten only on arrival: moving on to the next link on the way back must not
      // make the half-way position the new home
      const home = savedCamRef.current;
      animateCameraTo(home.x, home.y, home.scale, () => {
        savedCamRef.current = null;
      });
    } else {
      draw();
    }
  }, [highlightedNode, layout, nodeMap, animateCameraTo, draw]);

  // Pulse animation loop while a node is highlighted
  useEffect(() => {
    if (!highlightedNode || !layout) {
      if (pulseAnimRef.current != null) {
        cancelAnimationFrame(pulseAnimRef.current);
        pulseAnimRef.current = null;
      }
      draw();
      return;
    }

    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced) {
      pulsePhaseRef.current = 0.25;
      draw();
      return;
    }

    let last = performance.now();
    const tick = (now: number) => {
      const dt = (now - last) / 1000;
      last = now;
      pulsePhaseRef.current = (pulsePhaseRef.current + dt * 0.85) % 1000;
      draw();
      pulseAnimRef.current = requestAnimationFrame(tick);
    };
    pulseAnimRef.current = requestAnimationFrame(tick);

    return () => {
      if (pulseAnimRef.current != null) {
        cancelAnimationFrame(pulseAnimRef.current);
        pulseAnimRef.current = null;
      }
    };
  }, [highlightedNode, layout, draw]);

  useEffect(() => {
    return () => {
      stopCameraAnimation();
      if (pulseAnimRef.current != null) {
        cancelAnimationFrame(pulseAnimRef.current);
      }
    };
  }, [stopCameraAnimation]);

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

    const container = containerRef.current;
    let ro: ResizeObserver | null = null;
    if (container && typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(scheduleDraw);
      ro.observe(container);
    }

    return () => {
      window.removeEventListener("resize", scheduleDraw);
      ro?.disconnect();
      if (rafId != null) cancelAnimationFrame(rafId);
    };
  }, [draw]);

  const findNearestNode = (clientX: number, clientY: number): TreeLayoutNode | null => {
    const canvas = canvasRef.current;
    if (!canvas || !layout) return null;
    const rect = canvas.getBoundingClientRect();
    const mx = clientX - rect.left;
    const my = clientY - rect.top;
    const { x: cx, y: cy, scale } = camRef.current;
    const wx = (mx - rect.width / 2) / scale + cx;
    const wy = (my - rect.height / 2) / scale + cy;

    let best: TreeLayoutNode | null = null;
    let bestDistSq = (18 / scale) ** 2;
    for (const n of layout.nodes) {
      const dx = n.x - wx;
      const dy = n.y - wy;
      const d2 = dx * dx + dy * dy;
      if (d2 < bestDistSq) {
        bestDistSq = d2;
        best = n;
      }
    }
    return best;
  };

  const updateHover = (clientX: number, clientY: number) => {
    const nearest = findNearestNode(clientX, clientY);
    if (nearest && nearest.n) {
      const rect = canvasRef.current!.getBoundingClientRect();
      setHovered({ node: nearest, screenX: clientX - rect.left, screenY: clientY - rect.top });
    } else if (hovered) {
      setHovered(null);
    }
  };

  const handleWheel = (e: WheelEvent) => {
    e.preventDefault();
    const canvas = canvasRef.current;
    if (!canvas || e.deltaY === 0) return;
    stopCameraAnimation();
    savedCamRef.current = null;
    // Zoom around the pointer: the point under it stays where it is
    const rect = canvas.getBoundingClientRect();
    const dx = e.clientX - rect.left - rect.width / 2;
    const dy = e.clientY - rect.top - rect.height / 2;
    const { x, y, scale } = camRef.current;
    const next = Math.min(0.25, Math.max(0.015, scale * (e.deltaY < 0 ? 1.18 : 0.85)));
    camRef.current = { x: x + dx / scale - dx / next, y: y + dy / scale - dy / next, scale: next };
    draw();
    if (!dragRef.current.active) updateHover(e.clientX, e.clientY);
  };

  // React listens for wheel events passively, where preventDefault() does nothing and the page
  // scrolls while the tree zooms. A listener of our own can stop the scroll.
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
  }, []);

  const handleMouseDown = (e: React.MouseEvent) => {
    stopCameraAnimation();
    savedCamRef.current = null;
    dragRef.current = { active: true, lastX: e.clientX, lastY: e.clientY, moved: false };
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    if (dragRef.current.active) {
      const dx = e.clientX - dragRef.current.lastX;
      const dy = e.clientY - dragRef.current.lastY;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) dragRef.current.moved = true;
      camRef.current.x -= dx / camRef.current.scale;
      camRef.current.y -= dy / camRef.current.scale;
      dragRef.current.lastX = e.clientX;
      dragRef.current.lastY = e.clientY;
      draw();
      return;
    }

    updateHover(e.clientX, e.clientY);
  };

  const handleMouseUp = (e: React.MouseEvent) => {
    const wasMoved = dragRef.current.moved;
    dragRef.current.active = false;
    if (!wasMoved) {
      const hit = findNearestNode(e.clientX, e.clientY);
      if (hit && hit.n) {
        onSelectElement({
          kind: "passive",
          name: hit.n,
          subtitle:
            hit.t === "keystone"
              ? "Keystone"
              : hit.t === "notable"
              ? "Notable"
              : "Passive Node",
          data: { id: hit.id, name: hit.n, type: hit.t, stats: hit.s },
        });
      } else if (highlightedNode?.pinned) {
        onClearHighlight?.();
      }
    }
  };

  const zoomBy = (factor: number) => {
    stopCameraAnimation();
    savedCamRef.current = null;
    camRef.current.scale = Math.min(0.25, Math.max(0.015, camRef.current.scale * factor));
    draw();
  };

  const matchCount = highlightedNode?.nodes?.length ?? 1;
  const countTag =
    matchCount > 1 ? ` ${t("tree.nodes_count", { count: matchCount })}` : "";
  const highlightedBadge = highlightedNode
    ? highlightedNode.action === "remove"
      ? {
          label: `${t("tree.suggested_remove")}${countTag}`,
          border: "border-rose-500/60",
          pill: "bg-rose-500/20 text-rose-200 border border-rose-400/40",
          title: "text-rose-200",
        }
      : highlightedNode.action === "add"
      ? {
          label: previewPath
            ? t("tree.suggested_add_pts", {
                pts: previewPath.points,
                unit: previewPath.points === 1 ? t("tree.pt_one") : t("tree.pt_many"),
              })
            : t("tree.suggested_add"),
          border: "border-emerald-500/60",
          pill: "bg-emerald-500/20 text-emerald-200 border border-emerald-400/40",
          title: "text-emerald-200",
        }
      : highlightedNode.action === "neutral"
      ? {
          label: `${t("tree.not_allocated")}${
            previewPath
              ? ` (+${previewPath.points} ${previewPath.points === 1 ? t("tree.pt_one") : t("tree.pt_many")})`
              : ""
          }`,
          border: "border-slate-400/50",
          pill: "bg-slate-400/15 text-slate-200 border border-slate-400/40",
          title: "text-slate-100",
        }
      : {
          label: `${t("tree.allocated")}${countTag}`,
          border: "border-[#dfba78]/65",
          pill: "bg-[#dfba78]/15 text-[#f3dca4] border border-[#dfba78]/40",
          title: "text-[#f3dca4]",
        }
    : null;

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
      <div className="absolute left-3.5 top-3.5 z-10 flex flex-col gap-1.5">
        <button
          onClick={() => zoomBy(1.28)}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-[#3a1e20] bg-[#160d10]/90 text-[#f3e9dc] transition hover:border-[#dfba78]"
          title={t("tree.zoom_in")}
        >
          <Plus className="h-4 w-4" />
        </button>
        <button
          onClick={() => zoomBy(0.78)}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-[#3a1e20] bg-[#160d10]/90 text-[#f3e9dc] transition hover:border-[#dfba78]"
          title={t("tree.zoom_out")}
        >
          <Minus className="h-4 w-4" />
        </button>
        <button
          onClick={() => {
            onClearHighlight?.();
            if (!showPlan()) centerOnBuild();
          }}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-[#3a1e20] bg-[#160d10]/90 text-[#dfba78] transition hover:border-[#dfba78]"
          title={t("tree.center")}
        >
          <Crosshair className="h-4 w-4" />
        </button>
      </div>

      {/* Top-right Legend */}
      <div className="pointer-events-none absolute right-3.5 top-3.5 z-10 rounded-md border border-[#2c1618] bg-[#0d0809]/85 px-2.5 py-1.5 text-[11px] text-[#b8a5a1]">
        {selectedIds.length > 0 ? (
          <span>{t("tree.legend_build", { count: selectedIds.length })}</span>
        ) : (
          <span>{t("tree.legend_empty")}</span>
        )}
        {(usedSets.length > 0 || planNodes.size > 0) && (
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

      <canvas
        ref={canvasRef}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
        onMouseLeave={() => {
          dragRef.current.active = false;
          setHovered(null);
        }}
        className="h-full w-full cursor-grab active:cursor-grabbing"
      />

      {/* Chat-Linked Highlighted Node Card (compact bottom-left) */}
      {highlightedNode && highlightedBadge && (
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
      )}

      {/* Canvas Hover Tooltip */}
      {hovered && (
        <div
          style={{
            left: Math.min(hovered.screenX + 14, (containerRef.current?.clientWidth || 600) - 260),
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
          {planNodes.has(hovered.node.id) && (
            <div
              className="mt-1 text-[11px] font-semibold"
              style={{ color: HIGHLIGHT_COLORS[planNodes.get(hovered.node.id)!.action].ring }}
            >
              {planNodes.get(hovered.node.id)!.action === "add"
                ? `${t("respec.legend_take")} ${planNodes.get(hovered.node.id)!.entry.step}`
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
      )}
    </div>
  );
}
