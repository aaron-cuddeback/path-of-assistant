"use client";

import { type Dispatch, type ReactNode, type SetStateAction, useEffect, useState } from "react";
import { X } from "lucide-react";
import {
  type AttachedBuildElement,
  type BuildGuide,
  type MobalyticsItem,
  type MobalyticsSkill,
  getBuildGuide,
} from "@/lib/api";

export const DRAG_MIME = "application/x-poe2-element";

export function isRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

export function parseJsonRecord(raw: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function toItemElement(item: MobalyticsItem, prefix?: string): AttachedBuildElement {
  const slotLabel = prefix ? `${prefix} • ${item.slot_label}` : item.slot_label;
  return {
    kind: "item",
    name: item.name,
    subtitle: `${slotLabel}${item.is_unique ? " • Unique" : ""}`,
    icon_url: item.icon_url,
    data: { ...item },
  };
}

export function toSkillElement(skill: MobalyticsSkill): AttachedBuildElement {
  const label = skill.supports.length === 1 ? "Support Gem" : "Support Gems";
  return {
    kind: "skill",
    name: skill.name,
    subtitle: `${skill.supports.length} ${label}`,
    icon_url: skill.icon_url,
    data: { ...skill },
  };
}

async function fetchGuideOrNull(sessionId: string, variantIdx: number): Promise<BuildGuide | null> {
  try {
    return await getBuildGuide(sessionId, variantIdx);
  } catch {
    return null;
  }
}

export function useBuildGuide(
  sessionId: string | null,
  variantIdx: number,
  enabled = true,
  resetKey?: unknown
): [BuildGuide | null, Dispatch<SetStateAction<BuildGuide | null>>] {
  const [guide, setGuide] = useState<BuildGuide | null>(null);

  useEffect(() => {
    setGuide(null);
    if (!enabled || !sessionId) return;
    let current = true;
    void fetchGuideOrNull(sessionId, variantIdx).then((found) => {
      if (current) setGuide(found);
    });
    return () => {
      current = false;
    };
  }, [sessionId, variantIdx, enabled, resetKey]);

  return [guide, setGuide];
}

export interface ModalDialogFrameProps {
  panelClassName: string;
  icon: ReactNode;
  title: ReactNode;
  subtitle?: ReactNode;
  closeLabel: string;
  onClose: () => void;
  compactHeader?: boolean;
  children: ReactNode;
}

export function ModalDialogFrame({
  panelClassName,
  icon,
  title,
  subtitle,
  closeLabel,
  onClose,
  compactHeader = false,
  children,
}: ModalDialogFrameProps) {
  const headerPad = compactHeader ? "px-4 py-3" : "px-5 py-4";
  const closePad = compactHeader ? "p-1" : "p-1.5";
  const closeIconCls = compactHeader ? "h-4 w-4" : "h-5 w-5";
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm">
      <div
        className={`w-full rounded-lg border border-[#4f2428] bg-[#0d0809] shadow-[0_24px_64px_rgba(0,0,0,0.88)] ${panelClassName}`}
      >
        <div className={`flex items-center justify-between border-b border-[#2a1618] ${headerPad}`}>
          <div className={`flex items-center ${compactHeader ? "gap-2" : "gap-2.5"}`}>
            {icon}
            {subtitle !== undefined ? (
              <div>
                <h2 className="font-display text-base font-semibold text-[#f3e9dc]">{title}</h2>
                <p className="text-xs text-[#9c8985]">{subtitle}</p>
              </div>
            ) : compactHeader ? (
              <h3 className="font-display text-sm font-semibold text-[#f3e9dc]">{title}</h3>
            ) : (
              <h2 className="font-display text-base font-semibold text-[#f3e9dc]">{title}</h2>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className={`rounded ${closePad} text-[#9c8985] transition hover:bg-[#1d1012] hover:text-[#f3e9dc]`}
            aria-label={closeLabel}
          >
            <X className={closeIconCls} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function ErrorAlertBanner({
  message,
  compact = false,
}: {
  message: string | null | undefined;
  compact?: boolean;
}) {
  if (!message) return null;
  return (
    <div
      className={`rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 ${
        compact ? "py-1.5" : "py-2"
      } text-xs text-[#f2a7a7]`}
    >
      {message}
    </div>
  );
}
