"use client";

import { ReactNode } from "react";
import {
  ClipboardPaste,
  Coins,
  Search,
  Undo2,
  Waypoints,
} from "lucide-react";
import { useI18n } from "@/lib/i18n";

interface ChatToolbarProps {
  hasBuild: boolean;
  localChanges: number;
  undoing: boolean;
  onCompareItem: () => void;
  onUndo: () => void;
  /** Start a question in the input box for the player to finish. */
  onPrefill: (text: string) => void;
  /** Shown at the end of the row */
  children?: ReactNode;
}

/** Item and build questions, one click away from the chat input. */
export default function ChatToolbar(props: ChatToolbarProps) {
  const { t } = useI18n();
  const icon = "h-3.5 w-3.5 shrink-0 text-[#dfba78]";
  const tool = (label: string, title: string, glyph: ReactNode, onClick: () => void, disabled = false) => (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={title}
      className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-[#3f2023] bg-[#140b0c] px-2.5 py-1 text-[11px] font-medium text-[#e6dfd7] transition hover:border-[#dfba78] disabled:opacity-40"
    >
      {glyph}
      {label}
    </button>
  );
  return (
    <div className="mb-2 flex flex-wrap gap-1.5" role="toolbar" aria-label={t("toolbar.label")}>
      {tool(
        t("toolbar.compare"),
        props.hasBuild ? t("toolbar.compare_tip_build") : t("toolbar.compare_tip_nobuild"),
        <ClipboardPaste className={icon} />,
        props.onCompareItem
      )}
      {tool(
        t("toolbar.price"),
        t("toolbar.price_tip"),
        <Coins className={icon} />,
        () => props.onPrefill(t("toolbar.price_prefill"))
      )}
      {tool(
        t("toolbar.trade"),
        t("toolbar.trade_tip"),
        <Search className={icon} />,
        () => props.onPrefill(t("toolbar.trade_prefill"))
      )}
      {tool(
        t("toolbar.passive_path"),
        t("toolbar.passive_path_tip"),
        <Waypoints className={icon} />,
        () => props.onPrefill(t("toolbar.passive_path_prefill"))
      )}
      {props.localChanges > 0 &&
        tool(
          t("toolbar.undo_equipped", { count: props.localChanges }),
          t("toolbar.undo_tip"),
          <Undo2 className={icon} />,
          props.onUndo,
          props.undoing
        )}
      {props.children}
    </div>
  );
}
