"use client";

import { useEffect, useRef, useState } from "react";
import { AlertTriangle } from "lucide-react";
import {
  CliUsage,
  LOW_QUOTA,
  formatResetTime,
  getAppSettings,
  getCliQuota,
  getCliUsage,
} from "@/lib/settings";
import { useI18n } from "@/lib/i18n";

/** Reading the live quota starts the CLI, so do it at most this often. */
const QUOTA_REFRESH_MS = 5 * 60 * 1000;
/** Sooner after a failed reading, but not after every answer. */
const QUOTA_RETRY_MS = 60 * 1000;
/** The backend keeps a reading for a minute; ask after that, or it repeats the one from before the reset. */
const AFTER_RESET_MS = 65 * 1000;

type LowLimit = { group: string; remaining: number; resets_at: string | null };

interface CliQuotaAlertProps {
  /** Re-reads the state each time this goes back to false (an answer ended, Settings closed). */
  busy: boolean;
  onOpen: () => void;
}

/** A chip next to the chat tools, shown only while the main or fallback CLI is out of or low on quota. */
export default function CliQuotaAlert({ busy, onOpen }: CliQuotaAlertProps) {
  const { lang, t } = useI18n();
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [usage, setUsage] = useState<CliUsage | null>(null);
  const [low, setLow] = useState<LowLimit[]>([]);
  // The last reading: for which CLIs and models, when a new one is due, and when to take it even while idle
  const lastQuota = useRef<{ key: string; dueAt: number; wakeAt: number | null; low: LowLimit[] }>({
    key: "",
    dueAt: 0,
    wakeAt: null,
    low: [],
  });

  useEffect(() => {
    if (busy) return;
    let cancelled = false;
    let expiry: ReturnType<typeof setTimeout> | undefined;

    const refresh = async () => {
      const { cli } = await getAppSettings();
      const ids = [cli.provider, cli.fallback].filter(Boolean);
      const current = await getCliUsage();
      if (cancelled) return;
      const cooldowns = current.cooldowns.filter((c) => ids.includes(c.provider));
      setLabels(Object.fromEntries(cli.options.map((o) => [o.id, o.label])));
      setUsage({ ...current, cooldowns });

      // Come back when a cooldown ends or a low limit resets, even if the app sits idle until then
      const armTimer = () => {
        const times = cooldowns.map((c) => current.loaded_at + (c.seconds_left + 1) * 1000);
        if (lastQuota.current.wakeAt !== null) times.push(lastQuota.current.wakeAt);
        clearTimeout(expiry);
        if (times.length === 0) return;
        expiry = setTimeout(() => void refresh().catch(() => {}), Math.max(1000, Math.min(...times) - Date.now()));
      };
      armTimer();

      const last = lastQuota.current;
      const key = JSON.stringify(ids.map((id) => [id, cli.models?.[id] ?? ""]));
      const now = Date.now();
      if (last.key === key && now < last.dueAt && (last.wakeAt === null || now < last.wakeAt)) return;
      const quotas = await Promise.all(ids.map((id) => getCliQuota(id)));
      if (cancelled) return;

      const failed = quotas.some((q) => q.unavailable);
      const read = quotas.flatMap((q) =>
        q.groups
          .filter((g) => g.in_use)
          .flatMap((g) =>
            g.limits
              .filter((l) => l.remaining < LOW_QUOTA)
              .map((l) => ({ group: g.name, remaining: l.remaining, resets_at: l.resets_at }))
          )
      );
      // A failed reading says nothing about the quota: keep the warning it could not check
      const nextLow = failed && read.length === 0 && last.key === key ? last.low : read;
      const readAt = Date.now();
      const resets = nextLow.map((l) => Date.parse(l.resets_at ?? "") + AFTER_RESET_MS).filter((at) => at > readAt);
      const retryAt = readAt + QUOTA_RETRY_MS;
      if (failed && nextLow.length > 0) resets.push(retryAt);
      lastQuota.current = {
        key,
        dueAt: failed ? retryAt : readAt + QUOTA_REFRESH_MS,
        wakeAt: resets.length > 0 ? Math.min(...resets) : null,
        low: nextLow,
      };
      setLow(nextLow);
      armTimer();
    };

    // Non-fatal: no alert is better than an error about the alert
    void refresh().catch(() => {});
    return () => {
      cancelled = true;
      clearTimeout(expiry);
    };
  }, [busy]);

  const cooldowns = usage?.cooldowns ?? [];
  if (cooldowns.length === 0 && low.length === 0) return null;

  const percentOf = (l: LowLimit) => Math.floor(l.remaining * 100);
  const details = [
    ...cooldowns.map((c) =>
      t(c.estimated ? "usage.cooldown_estimated" : "usage.cooldown", {
        model: [labels[c.provider] ?? c.provider, c.model].filter(Boolean).join(" · "),
        time: formatResetTime(lang, (usage?.loaded_at ?? 0) + c.seconds_left * 1000),
      })
    ),
    ...low.map((l) =>
      [
        `${l.group}: ${t("usage.left", { percent: percentOf(l) })}`,
        l.resets_at && t("usage.resets", { time: formatResetTime(lang, l.resets_at) }),
      ]
        .filter(Boolean)
        .join(" · ")
    ),
  ].join("\n");
  const label =
    cooldowns.length > 0
      ? t("usage.alert_reached")
      : t("usage.alert_low", { percent: Math.min(...low.map(percentOf)) });

  return (
    <button
      type="button"
      onClick={onOpen}
      title={details}
      className="ml-auto inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-[#8f2929] bg-[#1d1012] px-2.5 py-1 text-[11px] font-medium text-[#f08a7e] transition hover:border-[#dfba78]"
    >
      <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
      {label}
    </button>
  );
}
