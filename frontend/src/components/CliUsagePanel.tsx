"use client";

import { useEffect, useRef, useState } from "react";
import { Clock, Loader2 } from "lucide-react";
import {
  type CliQuota,
  type CliUsage,
  LOW_QUOTA,
  type QuotaGroup,
  clearCliUsage,
  formatResetTime,
  getCliQuota,
  getCliUsage,
} from "@/lib/settings";
import { useI18n } from "@/lib/i18n";

interface CliUsagePanelProps {
  /** The main CLI, then the fallback when there is one */
  clis: { id: string; label: string }[];
  labelOf: (cli: string) => string;
  /** Opened from the quota alert: bring this panel into view */
  scrollIntoView: boolean;
}

async function fetchUsageOrNull(): Promise<CliUsage | null> {
  try {
    return await getCliUsage();
  } catch {
    return null;
  }
}

async function fetchSingleCliQuota(id: string): Promise<[string, CliQuota]> {
  try {
    return [id, await getCliQuota(id)];
  } catch {
    return [id, { groups: [], unavailable: true }];
  }
}

async function fetchAllCliQuotas(ids: string[]): Promise<Record<string, CliQuota>> {
  const entries = await Promise.all(ids.map((id) => fetchSingleCliQuota(id)));
  return Object.fromEntries(entries);
}

async function tryClearUsage(): Promise<boolean> {
  try {
    await clearCliUsage();
    return true;
  } catch {
    return false;
  }
}

function useCliUsageState(cliIds: string) {
  const [usage, setUsage] = useState<CliUsage | null>(null);
  const [failed, setFailed] = useState(false);
  const [quotas, setQuotas] = useState<Record<string, CliQuota>>({});

  useEffect(() => {
    let cancelled = false;
    void fetchUsageOrNull().then((u) => {
      if (cancelled) return;
      if (u) setUsage(u);
      else setFailed(true);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setQuotas({});
    const ids = cliIds.split(",").filter(Boolean);
    void fetchAllCliQuotas(ids).then((resolved) => {
      if (!cancelled) setQuotas(resolved);
    });
    return () => {
      cancelled = true;
    };
  }, [cliIds]);

  return { usage, setUsage, failed, setFailed, quotas };
}

function CooldownBanner({
  cooldown,
  loadedAt,
  labelOf,
}: {
  cooldown: CliUsage["cooldowns"][number];
  loadedAt: number;
  labelOf: (cli: string) => string;
}) {
  const { lang, t } = useI18n();
  const key = cooldown.estimated ? "usage.cooldown_estimated" : "usage.cooldown";
  return (
    <div className="flex items-start gap-2 rounded border border-[#8f2929] bg-[#1d1012] px-3 py-2 text-xs text-[#f3e9dc]">
      <Clock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
      <span className="min-w-0 break-words">
        {t(key, {
          model: [labelOf(cooldown.provider), cooldown.model].filter(Boolean).join(" · "),
          time: formatResetTime(lang, loadedAt + cooldown.seconds_left * 1000),
        })}
      </span>
    </div>
  );
}

function QuotaLimitRow({ limit }: { limit: QuotaGroup["limits"][number] }) {
  const { lang, t } = useI18n();
  const percent = Math.floor(limit.remaining * 100);
  const low = limit.remaining < LOW_QUOTA;
  const windowLabel =
    limit.window === "weekly"
      ? t("usage.weekly")
      : limit.window === "5h"
        ? t("usage.five_hour")
        : limit.name;

  return (
    <div>
      <div className="flex justify-between gap-3 text-xs text-[#9c8985]">
        <span>{windowLabel}</span>
        <span className="text-right tabular-nums">
          <span className={low ? "font-semibold text-[#f08a7e]" : "text-[#f3e9dc]"}>
            {t("usage.left", { percent })}
          </span>
          {limit.resets_at && ` · ${t("usage.resets", { time: formatResetTime(lang, limit.resets_at) })}`}
        </span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-[#2a1618]" aria-hidden>
        <div
          className={`h-full rounded-full ${low ? "bg-[#c8453a]" : "bg-[#dfba78]"}`}
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  );
}

function CliQuotaSection({
  id,
  label,
  quota,
}: {
  id: string;
  label: string;
  quota: CliQuota | undefined;
}) {
  const { t } = useI18n();
  if (!quota) {
    return (
      <div className="flex items-center gap-2 text-xs text-[#9c8985]">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        {t("usage.checking", { cli: label })}
      </div>
    );
  }
  if (quota.groups.length === 0) {
    return (
      <p className="text-xs text-[#9c8985]">
        {t(quota.unavailable ? "usage.quota_failed" : "usage.no_quota", { cli: label })}
      </p>
    );
  }
  return (
    <>
      {quota.groups.map((group) => (
        <div key={`${id}/${group.name}`} className="space-y-1.5">
          <div className="text-xs font-semibold text-[#e6dfd7]">
            {label} · {group.name}
          </div>
          {group.limits.map((limit) => (
            <QuotaLimitRow key={limit.window || limit.name} limit={limit} />
          ))}
        </div>
      ))}
    </>
  );
}

function UsageRequestsSection({
  requests,
  clearing,
  labelOf,
  onClear,
}: {
  requests: CliUsage["requests"];
  clearing: boolean;
  labelOf: (cli: string) => string;
  onClear: () => void;
}) {
  const { t } = useI18n();
  if (requests.length === 0) {
    return (
      <div className="border-t border-[#2a1618] pt-3">
        <p className="text-xs text-[#9c8985]">{t("usage.no_requests")}</p>
      </div>
    );
  }
  return (
    <div className="border-t border-[#2a1618] pt-3">
      <table className="w-full text-xs tabular-nums text-[#f3e9dc]">
        <thead className="text-[#9c8985]">
          <tr>
            <th className="pb-1 text-left font-normal">{t("usage.requests")}</th>
            <th className="pb-1 pl-3 text-right font-normal">{t("usage.today")}</th>
            <th className="pb-1 pl-3 text-right font-normal">{t("usage.week")}</th>
          </tr>
        </thead>
        <tbody>
          {requests.map((r) => (
            <tr key={`${r.provider}/${r.model}`}>
              <td className="break-all py-0.5">
                {[labelOf(r.provider), r.model].filter(Boolean).join(" · ")}
              </td>
              <td className="py-0.5 pl-3 text-right">{r.today}</td>
              <td className="py-0.5 pl-3 text-right">{r.week}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <button
        type="button"
        disabled={clearing}
        onClick={onClear}
        className="mt-2 text-xs text-[#9c8985] underline transition hover:text-[#f3e9dc] disabled:opacity-50"
      >
        {t("usage.clear")}
      </button>
    </div>
  );
}

export default function CliUsagePanel({ clis, labelOf, scrollIntoView }: CliUsagePanelProps) {
  const { t } = useI18n();
  const cliIds = clis.map((c) => c.id).join(",");
  const { usage, setUsage, failed, setFailed, quotas } = useCliUsageState(cliIds);
  const [clearing, setClearing] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (scrollIntoView) rootRef.current?.scrollIntoView({ block: "start" });
  }, [scrollIntoView]);

  const handleClear = async () => {
    setClearing(true);
    const ok = await tryClearUsage();
    if (ok) setUsage((prev) => (prev ? { ...prev, requests: [] } : prev));
    else setFailed(true);
    setClearing(false);
  };

  return (
    <div ref={rootRef} className="space-y-3 rounded border border-[#3a1e20] bg-[#090607] p-4">
      <div>
        <div className="text-sm font-semibold text-[#f3e9dc]">{t("usage.title")}</div>
        <p className="mt-0.5 text-xs text-[#9c8985]">{t("usage.desc")}</p>
      </div>

      {usage?.cooldowns.map((c) => (
        <CooldownBanner
          key={`${c.provider}/${c.model}`}
          cooldown={c}
          loadedAt={usage.loaded_at}
          labelOf={labelOf}
        />
      ))}

      {clis.map(({ id, label }) => (
        <CliQuotaSection key={id} id={id} label={label} quota={quotas[id]} />
      ))}

      {usage && (
        <UsageRequestsSection
          requests={usage.requests}
          clearing={clearing}
          labelOf={labelOf}
          onClear={() => void handleClear()}
        />
      )}
      {failed && <p className="text-xs text-[#f08a7e]">{t("usage.failed")}</p>}
    </div>
  );
}
