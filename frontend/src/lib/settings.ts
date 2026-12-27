import { authFetch } from "./auth";
// Choices saved by the backend (backend/data/app_settings.json), so they survive restarts and
// are seen by the CLI tool and the MCP server too.

import { translate } from "./translate";

const API_BASE = process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") ?? "";

export interface PriceCheckSetting {
  enabled: boolean;
  /** Where the current value comes from. "environment" cannot be changed from the app. */
  source: "environment" | "settings" | "env_file" | "default";
  locked: boolean;
  risk_note: string;
}

export interface CliSetting {
  provider: string;
  /** "" = no fallback */
  fallback: string;
  /** The model picked for each CLI; a CLI that is missing chooses automatically.
   *  Absent until the server restarts after an update from v1.7. */
  models?: Record<string, string>;
  options: { id: string; label: string; installed: boolean }[];
}

export type UiLanguage = "en" | "tr" | "de" | "fr" | "es" | "pt" | "ru" | "ja" | "ko" | "zh-TW";

export interface GeminiSetting {
  configured: boolean;
  source: "environment" | "settings" | "env_file" | "none";
}

export interface AppSettings {
  cli: CliSetting;
  gemini?: GeminiSetting;
  trade_price_check: PriceCheckSetting;
  open_in_app_window: boolean;
  ui_language?: UiLanguage;
}

function isObjectRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

async function readError(res: Response, fallback: string): Promise<string> {
  try {
    const body: unknown = await res.json();
    return isObjectRecord(body) && typeof body.detail === "string" ? body.detail : fallback;
  } catch {
    return fallback;
  }
}

export async function getAppSettings(): Promise<AppSettings> {
  const res = await authFetch(`${API_BASE}/api/settings`);
  if (!res.ok) throw new Error(await readError(res, translate("err.load_settings")));
  return res.json();
}

export interface CliUsage {
  /** Answered requests of the last 7 days */
  requests: { provider: string; model: string; today: number; week: number }[];
  /** Models whose quota ran out; "estimated" when the CLI did not say when it resets */
  cooldowns: { provider: string; model: string; seconds_left: number; estimated: boolean }[];
  /** When this was read (ms), the moment `seconds_left` counts from */
  loaded_at: number;
}

export interface QuotaGroup {
  name: string;
  limits: { window: string; name: string; remaining: number; resets_at: string | null }[];
  /** The app's models for this CLI draw from this group */
  in_use: boolean;
}

export interface CliQuota {
  /** Empty when the CLI does not report its quota */
  groups: QuotaGroup[];
  /** The CLI does report it, but it could not be read just now */
  unavailable: boolean;
}

/** Below this share of a limit the app warns about it */
export const LOW_QUOTA = 0.2;

export const formatResetTime = (lang: string, at: string | number) =>
  new Date(at).toLocaleString(lang, {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });

export async function getCliUsage(): Promise<CliUsage> {
  const res = await authFetch(`${API_BASE}/api/usage`);
  if (!res.ok) throw new Error(await readError(res, "Could not load the AI usage."));
  return { ...(await res.json()), loaded_at: Date.now() };
}

export async function clearCliUsage(): Promise<void> {
  const res = await authFetch(`${API_BASE}/api/usage`, { method: "DELETE" });
  if (!res.ok) throw new Error(await readError(res, "Could not clear the AI usage."));
}

export async function getCliQuota(cli: string): Promise<CliQuota> {
  const res = await authFetch(`${API_BASE}/api/usage/quota?cli=${encodeURIComponent(cli)}`);
  if (!res.ok) throw new Error(await readError(res, "Could not load the quota."));
  return res.json();
}

export const GITHUB_REPO_URL = "https://github.com/ariftahab/path-of-assistant";
export const SUPPORT_URL = "https://buymeacoffee.com/ariftahab";

export interface UpdateStatus {
  state: "idle" | "checking" | "up_to_date" | "update_available" | "restart_pending" | "error";
  current: string | null;
  latest: string | null;
  release_url: string;
  mode?: "git" | "zip";
  can_restart?: boolean;
  message: string | null;
}

export interface UpdateResult {
  status: "updated" | "up_to_date" | "failed" | "busy";
  method: "git" | "zip";
  previous_version: string;
  version: string;
  restart_required: boolean;
  can_restart?: boolean;
  warnings: string[];
  release_url: string;
  message: string;
}

export async function checkForUpdates(force = false): Promise<UpdateStatus> {
  try {
    const res = await authFetch(`${API_BASE}/api/update/status${force ? "?force=true" : ""}`);
    if (!res.ok) throw new Error(await readError(res, "Could not check for updates."));
    return res.json();
  } catch (err) {
    return {
      state: "error",
      current: null,
      latest: null,
      release_url: `${GITHUB_REPO_URL}/releases`,
      message: err instanceof Error ? err.message : "Could not check for updates.",
    };
  }
}

export async function runAppUpdate(): Promise<UpdateResult> {
  const res = await authFetch(`${API_BASE}/api/update`, { method: "POST" });
  if (!res.ok) throw new Error(await readError(res, translate("err.update")));
  return res.json();
}

export async function restartApp(): Promise<{ restarting: boolean; target_version: string | null }> {
  const res = await authFetch(`${API_BASE}/api/update/restart`, { method: "POST" });
  if (!res.ok) throw new Error(await readError(res, translate("err.restart")));
  return res.json();
}

const OPEN_TABS_KEY = "poa_open_tabs_v1";
const TAB_STALE_MS = 60_000;
const TAB_HEARTBEAT_MS = 20_000;

function filterFreshTabs(parsed: Record<string, unknown>, now: number): Record<string, number> {
  const fresh: Record<string, number> = {};
  for (const [id, ts] of Object.entries(parsed)) {
    if (typeof ts === "number" && now - ts < TAB_STALE_MS) {
      fresh[id] = ts;
    }
  }
  return fresh;
}

function readOpenTabs(): Record<string, number> {
  try {
    const raw = window.localStorage.getItem(OPEN_TABS_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    return isObjectRecord(parsed) ? filterFreshTabs(parsed, Date.now()) : {};
  } catch {
    return {};
  }
}

function writeOpenTabs(tabs: Record<string, number>): void {
  try {
    window.localStorage.setItem(OPEN_TABS_KEY, JSON.stringify(tabs));
  } catch {
    return;
  }
}

function canSendBeacon(): boolean {
  return typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function";
}

function notifyUpdateOnClose(): void {
  const url = `${API_BASE}/api/update/on-close`;
  const useBeacon = canSendBeacon();
  try {
    if (useBeacon && navigator.sendBeacon(url)) return;
    void authFetch(url, { method: "POST", keepalive: true });
  } catch {
    return;
  }
}

function createTabId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export function registerAutoUpdateOnClose(): () => void {
  if (typeof window === "undefined") return () => {};
  const tabId = createTabId();

  const touch = () => {
    const tabs = readOpenTabs();
    tabs[tabId] = Date.now();
    writeOpenTabs(tabs);
  };

  touch();
  const heartbeat = window.setInterval(touch, TAB_HEARTBEAT_MS);

  let notified = false;
  const handleClose = () => {
    if (notified) return;
    notified = true;
    const tabs = readOpenTabs();
    delete tabs[tabId];
    writeOpenTabs(tabs);
    if (Object.keys(tabs).length === 0) {
      notifyUpdateOnClose();
    }
  };

  window.addEventListener("pagehide", handleClose);
  window.addEventListener("beforeunload", handleClose);

  return () => {
    window.clearInterval(heartbeat);
    window.removeEventListener("pagehide", handleClose);
    window.removeEventListener("beforeunload", handleClose);
    const tabs = readOpenTabs();
    delete tabs[tabId];
    writeOpenTabs(tabs);
  };
}

const RESTART_INITIAL_DELAY_MS = 1500;
const RESTART_POLL_INTERVAL_MS = 750;

function sleepMs(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function readHealthVersion(body: unknown): string | null {
  if (!isObjectRecord(body)) return null;
  return typeof body.version === "string" ? body.version : null;
}

function hasSwitchedVersion(
  reportedVersion: string | null,
  previousVersion: string | null,
  targetVersion: string | null
): boolean {
  if (!targetVersion || targetVersion === previousVersion) return false;
  return reportedVersion === targetVersion;
}

async function probeHealthReady(
  previousVersion: string | null,
  targetVersion: string | null,
  sawDown: boolean
): Promise<{ ready: boolean; sawDown: boolean }> {
  try {
    const res = await authFetch(`${API_BASE}/api/health`, { cache: "no-store" });
    if (!res.ok) return { ready: false, sawDown: true };
    const version = readHealthVersion(await res.json());
    const ready = sawDown || hasSwitchedVersion(version, previousVersion, targetVersion);
    return { ready, sawDown };
  } catch {
    return { ready: false, sawDown: true };
  }
}

async function pollRestartUntil(
  deadline: number,
  previousVersion: string | null,
  targetVersion: string | null,
  sawDown: boolean
): Promise<boolean> {
  if (Date.now() >= deadline) return false;
  const next = await probeHealthReady(previousVersion, targetVersion, sawDown);
  if (next.ready) return true;
  await sleepMs(RESTART_POLL_INTERVAL_MS);
  return pollRestartUntil(deadline, previousVersion, targetVersion, next.sawDown);
}

export async function waitForServerRestart(
  previousVersion: string | null,
  targetVersion: string | null,
  timeoutMs = 90_000
): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  await sleepMs(RESTART_INITIAL_DELAY_MS);
  return pollRestartUntil(deadline, previousVersion, targetVersion, false);
}

async function saveSettings(patch: Record<string, unknown>): Promise<AppSettings> {
  const res = await authFetch(`${API_BASE}/api/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(await readError(res, translate("err.save")));
  return res.json();
}

export const setPriceCheckEnabled = (enabled: boolean) =>
  saveSettings({ trade_price_check_enabled: enabled });

export const setOpenInAppWindow = (enabled: boolean) =>
  saveSettings({ open_in_app_window: enabled });

export const setUiLanguage = (ui_language: UiLanguage) =>
  saveSettings({ ui_language });

export const setCliModel = (cli: string, model: string) =>
  saveSettings({ cli_model: { cli, model } });

export const setGeminiApiKey = (gemini_api_key: string) =>
  saveSettings({ gemini_api_key });
