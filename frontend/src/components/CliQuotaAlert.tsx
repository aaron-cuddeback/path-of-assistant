"use client";

import { type MutableRefObject, useEffect, useRef, useState } from "react";
import { AlertTriangle } from "lucide-react";
import {
  type CliQuota,
  type CliUsage,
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
type QuotaSnapshot = { key: string; dueAt: number; wakeAt: number | null; low: LowLimit[] };

interface CliQuotaAlertProps {
  /** Re-reads the state each time this goes back to false (an answer ended, Settings closed). */
  busy: boolean;
  onOpen: () => void;
}

function percentOf(limit: LowLimit): number {
  return Math.floor(limit.remaining * 100);
}

function extractInUseLowLimits(quotas: CliQuota[]): LowLimit[] {
  return quotas.flatMap((q) =>
    q.groups
      .filter((g) => g.in_use)
      .flatMap((g) =>
        g.limits
          .filter((l) => l.remaining < LOW_QUOTA)
          .map((l) => ({ group: g.name, remaining: l.remaining, resets_at: l.resets_at }))
      )
  );
}

function isSnapshotFresh(last: QuotaSnapshot, key: string, now: number): boolean {
  if (last.key !== key || now >= last.dueAt) return false;
  return last.wakeAt === null || now < last.wakeAt;
}

function pickNextLow(failed: boolean, read: LowLimit[], key: string, last: QuotaSnapshot): LowLimit[] {
  if (!failed || read.length > 0) return read;
  return last.key === key ? last.low : read;
}

function computeWakeTimestamp(nextLow: LowLimit[], failed: boolean, readAt: number): number | null {
  const resets = nextLow
    .map((l) => Date.parse(l.resets_at ?? "") + AFTER_RESET_MS)
    .filter((at) => at > readAt);
  if (failed && nextLow.length > 0) resets.push(readAt + QUOTA_RETRY_MS);
  return resets.length > 0 ? Math.min(...resets) : null;
}

function buildNextSnapshot(quotas: CliQuota[], key: string, last: QuotaSnapshot): QuotaSnapshot {
  const failed = quotas.some((q) => q.unavailable);
  const nextLow = pickNextLow(failed, extractInUseLowLimits(quotas), key, last);
  const readAt = Date.now();
  return {
    key,
    dueAt: failed ? readAt + QUOTA_RETRY_MS : readAt + QUOTA_REFRESH_MS,
    wakeAt: computeWakeTimestamp(nextLow, failed, readAt),
    low: nextLow,
  };
}

function nextWakeDelayMs(
  cooldowns: CliUsage["cooldowns"],
  loadedAt: number,
  wakeAt: number | null
): number | null {
  const times = cooldowns.map((c) => loadedAt + (c.seconds_left + 1) * 1000);
  if (wakeAt !== null) times.push(wakeAt);
  if (times.length === 0) return null;
  return Math.max(1000, Math.min(...times) - Date.now());
}

async function fetchUsageBundle() {
  try {
    const { cli } = await getAppSettings();
    const current = await getCliUsage();
    return { cli, current };
  } catch {
    return null;
  }
}

async function fetchQuotasOrNull(ids: string[]): Promise<CliQuota[] | null> {
  try {
    return await Promise.all(ids.map((id) => getCliQuota(id)));
  } catch {
    return null;
  }
}

async function syncQuotaLimits(opts: {
  ids: string[];
  cli: Awaited<ReturnType<typeof getAppSettings>>["cli"];
  lastQuota: MutableRefObject<QuotaSnapshot>;
  isCancelled: () => boolean;
  setLow: (low: LowLimit[]) => void;
}): Promise<boolean> {
  const { ids, cli, lastQuota, isCancelled, setLow } = opts;
  const key = JSON.stringify(ids.map((id) => [id, cli.models?.[id] ?? ""]));
  if (isSnapshotFresh(lastQuota.current, key, Date.now())) return false;
  const quotas = await fetchQuotasOrNull(ids);
  if (!quotas || isCancelled()) return false;
  const snapshot = buildNextSnapshot(quotas, key, lastQuota.current);
  lastQuota.current = snapshot;
  setLow(snapshot.low);
  return true;
}

async function refreshQuotaAlert(opts: {
  lastQuota: MutableRefObject<QuotaSnapshot>;
  isCancelled: () => boolean;
  setLabels: (labels: Record<string, string>) => void;
  setUsage: (usage: CliUsage) => void;
  setLow: (low: LowLimit[]) => void;
  scheduleWake: (cooldowns: CliUsage["cooldowns"], loadedAt: number) => void;
}): Promise<void> {
  const { lastQuota, isCancelled, setLabels, setUsage, setLow, scheduleWake } = opts;
  const bundle = await fetchUsageBundle();
  if (!bundle || isCancelled()) return;
  const { cli, current } = bundle;
  const ids = [cli.provider, cli.fallback].filter(Boolean);
  const cooldowns = current.cooldowns.filter((c) => ids.includes(c.provider));
  setLabels(Object.fromEntries(cli.options.map((o) => [o.id, o.label])));
  setUsage({ ...current, cooldowns });
  scheduleWake(cooldowns, current.loaded_at);
  if (await syncQuotaLimits({ ids, cli, lastQuota, isCancelled, setLow })) {
    scheduleWake(cooldowns, current.loaded_at);
  }
}

function useQuotaAlertState(busy: boolean) {
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [usage, setUsage] = useState<CliUsage | null>(null);
  const [low, setLow] = useState<LowLimit[]>([]);
  const lastQuota = useRef<QuotaSnapshot>({ key: "", dueAt: 0, wakeAt: null, low: [] });

  useEffect(() => {
    if (busy) return;
    let cancelled = false;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    const isCancelled = () => cancelled;

    const scheduleWake = (cooldowns: CliUsage["cooldowns"], loadedAt: number) => {
      clearTimeout(expiry);
      const delay = nextWakeDelayMs(cooldowns, loadedAt, lastQuota.current.wakeAt);
      if (delay !== null) expiry = setTimeout(() => void refresh(), delay);
    };

    const refresh = () =>
      refreshQuotaAlert({ lastQuota, isCancelled, setLabels, setUsage, setLow, scheduleWake });

    void refresh();
    return () => {
      cancelled = true;
      clearTimeout(expiry);
    };
  }, [busy]);

  return { labels, usage, low };
}

function formatCooldownLines(opts: {
  cooldowns: CliUsage["cooldowns"];
  labels: Record<string, string>;
  loadedAt: number;
  lang: string;
  t: ReturnType<typeof useI18n>["t"];
}): string[] {
  const { cooldowns, labels, loadedAt, lang, t } = opts;
  return cooldowns.map((c) =>
    t(c.estimated ? "usage.cooldown_estimated" : "usage.cooldown", {
      model: [labels[c.provider] ?? c.provider, c.model].filter(Boolean).join(" · "),
      time: formatResetTime(lang, loadedAt + c.seconds_left * 1000),
    })
  );
}

function formatLowLimitLines(
  low: LowLimit[],
  lang: string,
  t: ReturnType<typeof useI18n>["t"]
): string[] {
  return low.map((l) => {
    const base = `${l.group}: ${t("usage.left", { percent: percentOf(l) })}`;
    if (!l.resets_at) return base;
    return `${base} · ${t("usage.resets", { time: formatResetTime(lang, l.resets_at) })}`;
  });
}

/** A chip next to the chat tools, shown only while the main or fallback CLI is out of or low on quota. */
export default function CliQuotaAlert({ busy, onOpen }: CliQuotaAlertProps) {
  const { lang, t } = useI18n();
  const { labels, usage, low } = useQuotaAlertState(busy);

  const cooldowns = usage?.cooldowns ?? [];
  if (cooldowns.length === 0 && low.length === 0) return null;

  const details = [
    ...formatCooldownLines({ cooldowns, labels, loadedAt: usage?.loaded_at ?? 0, lang, t }),
    ...formatLowLimitLines(low, lang, t),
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
