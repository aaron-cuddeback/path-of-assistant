"use client";

import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Loader2 } from "lucide-react";
import { ModelOption, fetchAvailableModels } from "@/lib/api";
import { useI18n } from "@/lib/i18n";

interface CliModelPickerProps {
  cli: string;
  cliLabel: string;
  /** "" = chosen automatically */
  selected: string;
  disabled: boolean;
  onSelect: (model: string) => void;
}

export default function CliModelPicker({
  cli,
  cliLabel,
  selected,
  disabled,
  onSelect,
}: CliModelPickerProps) {
  const { t } = useI18n();
  const [models, setModels] = useState<ModelOption[] | null>(null);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    setModels(null);
    fetchAvailableModels(cli)
      .then((res) => {
        if (!cancelled) setModels(res.models);
      })
      .catch(() => {
        if (!cancelled) setModels([]);
      });
    return () => {
      cancelled = true;
    };
  }, [cli]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const choose = (id: string) => {
    setOpen(false);
    if (id !== selected) onSelect(id);
  };

  const selectedLabel = models?.find((m) => m.id === selected)?.label || selected || t("model.auto");
  const rowClass = (active: boolean) =>
    `flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-xs transition ${
      active ? "bg-[#1c1508] text-[#dfba78]" : "text-[#e6dfd7] hover:bg-[#1d1012] hover:text-[#f3e9dc]"
    }`;

  return (
    <div className="flex items-center justify-between gap-4">
      <div>
        <div className="text-sm font-semibold text-[#f3e9dc]">{t("model.title", { cli: cliLabel })}</div>
        <p className="mt-0.5 text-xs text-[#9c8985]">
          Allowlisted {cliLabel} models for chat and overlay answers.
        </p>
      </div>
      <div ref={rootRef} className="relative shrink-0">
        <button
          type="button"
          aria-label={t("model.title", { cli: cliLabel })}
          aria-haspopup="listbox"
          aria-expanded={open}
          disabled={disabled}
          onClick={() => setOpen((o) => !o)}
          className={`inline-flex w-[196px] items-center justify-between gap-2 rounded border bg-[#160b0d] px-2.5 py-1.5 text-xs transition disabled:opacity-50 ${
            open
              ? "border-[#dfba78] text-[#f3dca4]"
              : "border-[#4a2023] text-[#f3e9dc] hover:border-[#8f2929]"
          }`}
        >
          <span className="truncate" title={selectedLabel}>
            {selectedLabel}
          </span>
          <ChevronDown
            className={`h-3.5 w-3.5 shrink-0 text-[#9c8985] transition-transform ${
              open ? "rotate-180 text-[#dfba78]" : ""
            }`}
          />
        </button>
        {open && (
          <div className="absolute right-0 z-20 mt-1.5 w-[260px] rounded border border-[#4f2428] bg-[#0d0809] shadow-[0_16px_40px_rgba(0,0,0,0.92)]">
            <div role="listbox" aria-label={t("model.title", { cli: cliLabel })} className="max-h-72 overflow-y-auto py-1">
              <button
                type="button"
                role="option"
                aria-selected={selected === ""}
                onClick={() => choose("")}
                className={rowClass(selected === "")}
              >
                <span>{t("model.auto")}</span>
                {selected === "" && <Check className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />}
              </button>
              {models === null && (
                <div className="flex items-center gap-2 px-3 py-1.5 text-xs text-[#9c8985]">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  {t("model.loading")}
                </div>
              )}
              {(models ?? []).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  role="option"
                  aria-selected={m.id === selected}
                  onClick={() => choose(m.id)}
                  className={rowClass(m.id === selected)}
                >
                  <span className="truncate" title={m.label}>
                    {m.label}
                  </span>
                  {m.id === selected && <Check className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
