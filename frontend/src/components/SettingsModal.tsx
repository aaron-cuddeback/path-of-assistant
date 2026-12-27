"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  ExternalLink,
  Github,
  Globe,
  Heart,
  Loader2,
  RefreshCw,
  RotateCw,
  Settings,
} from "lucide-react";
import CliModelPicker from "./CliModelPicker";
import CliUsagePanel from "./CliUsagePanel";
import { ErrorAlertBanner, ModalDialogFrame } from "./MobalyticsPanel";
import OverlaySettingsPanel from "./OverlaySettingsPanel";
import {
  type AppSettings,
  GITHUB_REPO_URL,
  type PriceCheckSetting,
  SUPPORT_URL,
  type UiLanguage,
  type UpdateResult,
  type UpdateStatus,
  checkForUpdates,
  getAppSettings,
  restartApp,
  runAppUpdate,
  setCliModel,
  setGeminiApiKey,
  setOpenInAppWindow,
  setPriceCheckEnabled,
  waitForServerRestart,
} from "@/lib/settings";
import { UI_LANGUAGES, isUiLanguage, useI18n } from "@/lib/i18n";
import { errorText } from "@/lib/translate";

const IDLE_UPDATE: UpdateStatus = {
  state: "idle",
  current: null,
  latest: null,
  release_url: `${GITHUB_REPO_URL}/releases`,
  message: null,
};

const CLI_SELECT_CLS =
  "w-[196px] shrink-0 rounded border border-[#4a2023] bg-[#160b0d] px-2.5 py-1.5 text-xs text-[#f3e9dc] transition hover:border-[#8f2929] focus:border-[#dfba78] focus:outline-none disabled:opacity-50";

interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** Open at the AI usage panel instead of the top */
  showUsage?: boolean;
}

function buildUpdateResultPayload(
  updateStatus: UpdateStatus,
  status: UpdateResult["status"],
  restartRequired: boolean,
  message: string
): UpdateResult {
  const currentVersion = updateStatus.current ?? "";
  const canRestart = restartRequired ? (status === "updated" ? true : updateStatus.can_restart) : undefined;
  return {
    status,
    method: updateStatus.mode ?? "zip",
    previous_version: currentVersion,
    version: restartRequired ? updateStatus.latest ?? currentVersion : currentVersion,
    restart_required: restartRequired,
    can_restart: canRestart,
    warnings: [],
    release_url: updateStatus.release_url,
    message,
  };
}

function applySuccessfulUpdateStatus(prev: UpdateStatus, result: UpdateResult): UpdateStatus {
  if (result.status !== "updated" && result.status !== "up_to_date") return prev;
  return {
    ...prev,
    state: result.restart_required ? "restart_pending" : "up_to_date",
    latest: result.version,
    release_url: result.release_url,
    can_restart: result.can_restart,
    message: null,
  };
}

async function performServerRestart(currentVersion: string | null, timeoutMsg: string): Promise<void> {
  const { target_version } = await restartApp();
  const ready = await waitForServerRestart(currentVersion, target_version);
  if (!ready) throw new Error(timeoutMsg);
  window.location.reload();
}

function useInitialUpdateCheck(isOpen: boolean, setUpdateStatus: React.Dispatch<React.SetStateAction<UpdateStatus>>) {
  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    setUpdateStatus((prev) => ({ ...prev, state: "checking", message: null }));
    void checkForUpdates().then((status) => {
      if (!cancelled) setUpdateStatus(status);
    });
    return () => {
      cancelled = true;
    };
  }, [isOpen, setUpdateStatus]);
}

function useAppUpdaterState(isOpen: boolean, restartReloadMsg: string, restartTimeoutMsg: string) {
  const [updateStatus, setUpdateStatus] = useState<UpdateStatus>(IDLE_UPDATE);
  const [updating, setUpdating] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [updateResult, setUpdateResult] = useState<UpdateResult | null>(null);
  useInitialUpdateCheck(isOpen, setUpdateStatus);

  const isBusy = updating || restarting;

  const handleRecheck = async () => {
    if (updateStatus.state === "checking" || isBusy) return;
    setUpdateResult(null);
    setUpdateStatus((prev) => ({ ...prev, state: "checking", message: null }));
    setUpdateStatus(await checkForUpdates(true));
  };

  const handleRestart = async () => {
    if (isBusy) return;
    setRestarting(true);
    setUpdateResult(buildUpdateResultPayload(updateStatus, "updated", true, restartReloadMsg));
    try {
      await performServerRestart(updateStatus.current, restartTimeoutMsg);
    } catch (err) {
      setRestarting(false);
      setUpdateResult(buildUpdateResultPayload(updateStatus, "failed", true, errorText("err.restart", err)));
    }
  };

  const handleUpdate = async () => {
    if (isBusy) return;
    setUpdating(true);
    setUpdateResult(null);
    try {
      const res = await runAppUpdate();
      setUpdateResult(res);
      setUpdateStatus((prev) => applySuccessfulUpdateStatus(prev, res));
    } catch (err) {
      setUpdateResult(buildUpdateResultPayload(updateStatus, "failed", false, errorText("err.update", err)));
    } finally {
      setUpdating(false);
    }
  };

  return { updateStatus, updating, restarting, updateResult, handleRecheck, handleRestart, handleUpdate };
}

function ToggleSwitch({
  checked,
  ariaLabel,
  disabled,
  onClick,
}: {
  checked: boolean;
  ariaLabel: string;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      onClick={onClick}
      disabled={disabled}
      className={`relative mt-0.5 h-6 w-11 shrink-0 rounded-full border transition disabled:cursor-not-allowed disabled:opacity-50 ${
        checked ? "border-[#dfba78] bg-[#6e4a1f]" : "border-[#4a2225] bg-[#190e10]"
      }`}
    >
      <span
        className={`absolute top-0.5 rounded-full bg-[#f3dca4] transition-all ${
          checked ? "left-[22px]" : "left-0.5"
        }`}
        style={{ height: 18, width: 18 }}
      />
    </button>
  );
}

function LanguageSettingsCard({
  lang,
  saving,
  onSelectLanguage,
}: {
  lang: UiLanguage;
  saving: boolean;
  onSelectLanguage: (next: UiLanguage) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="rounded border border-[#3a1e20] bg-[#090607] p-4">
      <div className="flex items-center justify-between gap-4">
        <div>
          <label
            htmlFor="ui-language"
            className="inline-flex items-center gap-1.5 text-sm font-semibold text-[#f3e9dc]"
          >
            <Globe className="h-4 w-4 text-[#dfba78]" />
            {t("settings.language_title")}
          </label>
          <p className="mt-0.5 text-xs text-[#9c8985]">{t("settings.language_desc")}</p>
        </div>
        <select
          id="ui-language"
          value={lang}
          disabled={saving}
          onChange={(e) => {
            if (isUiLanguage(e.target.value)) onSelectLanguage(e.target.value);
          }}
          className={CLI_SELECT_CLS}
        >
          {UI_LANGUAGES.map((opt) => (
            <option key={opt.id} value={opt.id}>
              {opt.id === "en" ? opt.nativeLabel : `${opt.nativeLabel} (${opt.englishLabel})`}
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}

function GeminiApiSettingsCard({
  settings,
  saving,
  onSaveKey,
  onSelectModel,
}: {
  settings: AppSettings;
  saving: boolean;
  onSaveKey: (key: string) => void;
  onSelectModel: (model: string) => void;
}) {
  const [apiKeyDraft, setApiKeyDraft] = useState("");
  const configured = Boolean(settings.gemini?.configured);
  const desc = configured
    ? `Configured via ${settings.gemini?.source}. Calls only the 18 PoE 2 MCP tools with no shell access.`
    : "Enter a Google Gemini API key to enable shell-free chat backed by the 18 PoE 2 MCP tools.";
  const badgeTone = configured
    ? "border-emerald-700/60 bg-emerald-950/60 text-emerald-300"
    : "border-[#7a5a1e]/60 bg-[#1c1508] text-[#e9cf94]";

  return (
    <div className="space-y-3 rounded border border-[#3a1e20] bg-[#090607] p-4">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="text-sm font-semibold text-[#f3e9dc]">Google Gemini API (MCP-only)</div>
          <p className="mt-0.5 text-xs text-[#9c8985]">{desc}</p>
        </div>
        <span className={`shrink-0 rounded border px-2 py-0.5 text-[11px] font-medium ${badgeTone}`}>
          {configured ? "Configured" : "Not set"}
        </span>
      </div>
      <div className="flex items-center gap-2">
        <input
          type="password"
          value={apiKeyDraft}
          onChange={(e) => setApiKeyDraft(e.target.value)}
          placeholder={configured ? "Replace saved Gemini API key" : "Paste GEMINI_API_KEY"}
          aria-label="Gemini API key"
          autoComplete="off"
          spellCheck={false}
          className="min-w-0 flex-1 rounded border border-[#4a2023] bg-[#160b0d] px-2.5 py-1.5 text-xs text-[#f3e9dc] placeholder:text-[#8a7672] focus:border-[#dfba78] focus:outline-none"
        />
        <button
          type="button"
          disabled={saving || !apiKeyDraft.trim()}
          onClick={() => {
            const key = apiKeyDraft.trim();
            setApiKeyDraft("");
            onSaveKey(key);
          }}
          className="rounded border border-[#8f6a2e] bg-[#4c3416] px-3 py-1.5 text-xs font-medium text-[#f3e9dc] transition hover:bg-[#6e4a1f] disabled:opacity-50"
        >
          Save
        </button>
        {settings.gemini?.source === "settings" && (
          <button
            type="button"
            disabled={saving}
            onClick={() => onSaveKey("")}
            className="rounded border border-[#4a2023] bg-[#160b0d] px-2.5 py-1.5 text-xs text-[#c9b7b0] transition hover:border-[#8f2929] hover:text-[#f3e9dc] disabled:opacity-50"
          >
            Clear
          </button>
        )}
      </div>
      <CliModelPicker
        cli="gemini"
        cliLabel="Gemini"
        selected={settings.cli.models?.gemini ?? ""}
        disabled={saving}
        onSelect={onSelectModel}
      />
    </div>
  );
}

function PriceCheckSettingsCard({
  price,
  saving,
  onToggle,
}: {
  price: PriceCheckSetting;
  saving: boolean;
  onToggle: () => void;
}) {
  const { t, ts } = useI18n();
  const statusKey = price.locked
    ? "settings.price_locked"
    : price.enabled
      ? "settings.currently_on"
      : "settings.currently_off";

  return (
    <div className="rounded border border-[#3a1e20] bg-[#090607] p-4">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="text-sm font-semibold text-[#f3e9dc]">{t("settings.price_title")}</div>
          <p className="mt-0.5 text-xs text-[#9c8985]">{t("settings.price_desc")}</p>
        </div>
        <ToggleSwitch
          checked={price.enabled}
          ariaLabel={t("settings.price_title")}
          disabled={price.locked || saving}
          onClick={onToggle}
        />
      </div>
      <div className="mt-3 flex gap-2 rounded border border-[#7a5a1e]/60 bg-[#1c1508] px-3 py-2.5 text-xs leading-relaxed text-[#e9cf94]">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[#dfba78]" />
        <div>
          <span className="font-semibold">{t("settings.risk")} </span>
          {ts(price.risk_note)}
        </div>
      </div>
      <p className="mt-2.5 text-[11px] text-[#8a7672]">{t(statusKey)}</p>
    </div>
  );
}

function AppWindowSettingsCard({
  openInAppWindow,
  saving,
  onToggle,
}: {
  openInAppWindow: boolean;
  saving: boolean;
  onToggle: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="rounded border border-[#3a1e20] bg-[#090607] p-4">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="text-sm font-semibold text-[#f3e9dc]">{t("settings.window_label")}</div>
          <p className="mt-0.5 text-xs text-[#9c8985]">{t("settings.window_desc")}</p>
        </div>
        <ToggleSwitch
          checked={openInAppWindow}
          ariaLabel={t("settings.window_label")}
          disabled={saving}
          onClick={onToggle}
        />
      </div>
    </div>
  );
}

function UpdateAvailableBadge({ status }: { status: UpdateStatus }) {
  const { t } = useI18n();
  if (!status.latest) return null;
  return (
    <a
      href={status.release_url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 rounded border border-[#7a5a1e]/70 bg-[#1c1508] px-1.5 py-0.5 text-[11px] font-medium text-[#e9cf94] transition hover:border-[#dfba78]"
    >
      {t("settings.available", { version: status.latest })}
      <ExternalLink className="h-2.5 w-2.5" />
    </a>
  );
}

function UpdateStatusIndicator({ status }: { status: UpdateStatus }) {
  const { t, ts } = useI18n();
  if (status.state === "checking") {
    return (
      <span className="inline-flex items-center gap-1 text-[#8a7672]">
        <Loader2 className="h-3 w-3 animate-spin" />
        {t("settings.checking")}
      </span>
    );
  }
  if (status.state === "up_to_date") {
    return (
      <span className="inline-flex items-center gap-1 text-emerald-400">
        <CheckCircle2 className="h-3 w-3" />
        {t("settings.up_to_date")}
      </span>
    );
  }
  if (status.state === "update_available") return <UpdateAvailableBadge status={status} />;
  if (status.state === "restart_pending") {
    const prefix = status.latest ? `v${status.latest} · ` : "";
    return <span className="text-[#e9cf94]">{prefix}{t("settings.restart_to_finish")}</span>;
  }
  return status.state === "error" && status.message ? (
    <span className="text-[#8a7672]">{ts(status.message)}</span>
  ) : null;
}

function UpdateResultNotice({ result }: { result: UpdateResult }) {
  const { t, ts } = useI18n();
  const ok = result.status === "updated" || result.status === "up_to_date";
  const showReleaseLink = result.status === "failed" || result.warnings.length > 0;
  return (
    <div
      className={`rounded border px-3 py-2 text-[11px] leading-relaxed ${
        ok
          ? "border-emerald-800/60 bg-emerald-950/30 text-emerald-200"
          : "border-[#8f2929]/60 bg-[#240d0f] text-[#f2a7a7]"
      }`}
    >
      <div>{ts(result.message)}</div>
      {result.warnings.map((w) => (
        <div key={w} className="mt-1 text-[#e9cf94]">
          {ts(w)}
        </div>
      ))}
      {showReleaseLink && (
        <a
          href={result.release_url}
          target="_blank"
          rel="noopener noreferrer"
          className="mt-1 inline-flex items-center gap-1 font-medium text-[#dfba78] underline underline-offset-2 hover:text-[#f3dca4]"
        >
          {t("settings.release_page")}
          <ExternalLink className="h-2.5 w-2.5" />
        </a>
      )}
    </div>
  );
}

const PRIMARY_UPDATE_BTN_CLS =
  "inline-flex items-center gap-1 rounded border border-[#dfba78]/80 bg-[#6e4a1f] px-2 py-1 text-[11px] font-semibold text-[#f3e9dc] transition hover:bg-[#845a25] disabled:cursor-not-allowed disabled:opacity-60";

function RestartPendingButton({
  restarting,
  updating,
  onRestart,
}: {
  restarting: boolean;
  updating: boolean;
  onRestart: () => void;
}) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      onClick={onRestart}
      disabled={restarting || updating}
      className={PRIMARY_UPDATE_BTN_CLS}
    >
      {restarting ? <Loader2 className="h-3 w-3 animate-spin" /> : <RotateCw className="h-3 w-3" />}
      {t(restarting ? "settings.restarting" : "settings.restart")}
    </button>
  );
}

function PrimaryUpdateButton({
  updater,
}: {
  updater: ReturnType<typeof useAppUpdaterState>;
}) {
  const { t } = useI18n();
  const { updateStatus, updating, restarting, handleUpdate, handleRestart } = updater;
  if (updateStatus.state === "update_available") {
    return (
      <button type="button" onClick={() => void handleUpdate()} disabled={updating} className={PRIMARY_UPDATE_BTN_CLS}>
        {updating ? <Loader2 className="h-3 w-3 animate-spin" /> : <Download className="h-3 w-3" />}
        {t(updating ? "settings.updating" : "settings.update")}
      </button>
    );
  }
  if (updateStatus.state === "restart_pending" && updateStatus.can_restart) {
    return (
      <RestartPendingButton
        restarting={restarting}
        updating={updating}
        onRestart={() => void handleRestart()}
      />
    );
  }
  return null;
}

function UpdateActionButtons({
  updater,
}: {
  updater: ReturnType<typeof useAppUpdaterState>;
}) {
  const { t } = useI18n();
  const isChecking = updater.updateStatus.state === "checking";
  const isWorking = updater.updating || updater.restarting;
  return (
    <>
      <PrimaryUpdateButton updater={updater} />
      <button
        type="button"
        onClick={() => void updater.handleRecheck()}
        disabled={isChecking || isWorking}
        title={t("settings.check_updates")}
        aria-label={t("settings.check_updates")}
        className="inline-flex items-center gap-1 text-xs text-[#9c8985] transition hover:text-[#dfba78] disabled:opacity-50"
      >
        <RefreshCw className={`h-3 w-3 ${isChecking ? "animate-spin" : ""}`} />
        {t("settings.check")}
      </button>
    </>
  );
}

function SettingsModalFooter({
  updater,
}: {
  updater: ReturnType<typeof useAppUpdaterState>;
}) {
  const { t } = useI18n();
  const currentVersion = updater.updateStatus.current;
  return (
    <div className="space-y-2 border-t border-[#2a1618] px-5 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
          <span className="text-[#9c8985]">
            Path of Assistant{currentVersion ? ` v${currentVersion}` : ""}
          </span>
          <UpdateStatusIndicator status={updater.updateStatus} />
        </div>
        <div className="flex shrink-0 items-center gap-3">
          <UpdateActionButtons updater={updater} />
          <a
            href={SUPPORT_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-[#b58a42]/80 bg-gradient-to-b from-[#24170c] to-[#150d07] px-3 py-1 text-xs font-semibold text-[#f2d291] transition hover:border-[#ebd094] hover:text-[#fff0c9]"
          >
            <Heart className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
            {t("common.support")}
          </a>
          <a
            href={GITHUB_REPO_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-[#dfba78] transition hover:text-[#f3dca4]"
          >
            <Github className="h-3.5 w-3.5" />
            GitHub
            <ExternalLink className="h-3 w-3" />
          </a>
        </div>
      </div>
      {updater.updateResult && <UpdateResultNotice result={updater.updateResult} />}
    </div>
  );
}

function useAppSettingsState(isOpen: boolean) {
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    setError(null);
    getAppSettings()
      .then((s) => {
        if (!cancelled) setSettings(s);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText("err.load_settings", err));
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen]);

  const save = async (change: () => Promise<AppSettings>) => {
    if (saving) return;
    setSaving(true);
    setError(null);
    try {
      setSettings(await change());
    } catch (err) {
      setError(errorText("err.save", err));
    } finally {
      setSaving(false);
    }
  };

  return { settings, setSettings, saving, setSaving, error, setError, save };
}

function LoadedSettingsCards({
  settings,
  saving,
  showUsage,
  save,
}: {
  settings: AppSettings;
  saving: boolean;
  showUsage: boolean;
  save: (change: () => Promise<AppSettings>) => Promise<void>;
}) {
  const { cli, trade_price_check: price } = settings;
  const cliLabel = (id: string) => cli.options.find((o) => o.id === id)?.label ?? id;
  const clis = [cli.provider, cli.fallback].filter(Boolean).map((id) => ({ id, label: cliLabel(id) }));

  return (
    <>
      <GeminiApiSettingsCard
        settings={settings}
        saving={saving}
        onSaveKey={(key) => void save(() => setGeminiApiKey(key))}
        onSelectModel={(model) => void save(() => setCliModel("gemini", model))}
      />
      <CliUsagePanel clis={clis} labelOf={cliLabel} scrollIntoView={showUsage} />
      <PriceCheckSettingsCard
        price={price}
        saving={saving}
        onToggle={() => {
          if (!price.locked) void save(() => setPriceCheckEnabled(!price.enabled));
        }}
      />
      <AppWindowSettingsCard
        openInAppWindow={settings.open_in_app_window}
        saving={saving}
        onToggle={() => void save(() => setOpenInAppWindow(!settings.open_in_app_window))}
      />
    </>
  );
}

export default function SettingsModal({ isOpen, onClose, showUsage = false }: SettingsModalProps) {
  const { lang, setLang, t } = useI18n();
  const { settings, setSettings, saving, setSaving, error, setError, save } = useAppSettingsState(isOpen);
  const updater = useAppUpdaterState(isOpen, t("settings.restart_reload"), t("settings.restart_timeout"));

  if (!isOpen) return null;

  const handleLanguageChange = async (next: UiLanguage) => {
    setSaving(true);
    setError(null);
    try {
      await setLang(next);
      setSettings((prev) => (prev ? { ...prev, ui_language: next } : prev));
    } catch (err) {
      setError(errorText("err.save", err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <ModalDialogFrame
      panelClassName="max-h-[90vh] max-w-lg overflow-y-auto"
      icon={<Settings className="h-5 w-5 text-[#dfba78]" />}
      title={t("settings.title")}
      closeLabel={t("settings.close")}
      onClose={onClose}
    >
      <div className="space-y-4 p-5">
        <LanguageSettingsCard
          lang={lang}
          saving={saving}
          onSelectLanguage={(next) => void handleLanguageChange(next)}
        />
        {settings ? (
          <LoadedSettingsCards settings={settings} saving={saving} showUsage={showUsage} save={save} />
        ) : (
          !error && (
            <div className="flex items-center gap-2 text-xs text-[#9c8985]">
              <Loader2 className="h-4 w-4 animate-spin" />
              {t("settings.loading")}
            </div>
          )
        )}
        <OverlaySettingsPanel />
        <ErrorAlertBanner message={error} />
      </div>
      <SettingsModalFooter updater={updater} />
    </ModalDialogFrame>
  );
}
