"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { MapPin, PanelRightOpen } from "lucide-react";
import {
  type ClientLogState,
  type OverlayPreferences,
  type OverlayStateResponse,
  getOverlayState,
  launchInGameOverlay,
  sendOverlayCommand,
  updateOverlayConfig,
} from "@/lib/api";
import { type DrawerHotkey, hotkeyFromEvent } from "@/lib/hotkey";
import { useI18n } from "@/lib/i18n";
import { errorText, serverText, translate } from "@/lib/translate";

const BUTTON =
  "rounded border border-[#4c2d23] bg-[#1a0e10] px-2.5 py-1 text-[11px] font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50";

export function useHotkeyCaptureListener(
  active: boolean,
  onCancel: () => void,
  onCaptured: (key: DrawerHotkey) => void
): void {
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (e.key === "Escape") {
        onCancel();
        return;
      }
      const key = hotkeyFromEvent(e);
      if (key) onCaptured(key);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [active, onCancel, onCaptured]);
}

export function ClientLogPathInputRow({
  value,
  onChange,
  onSave,
  buttonClassName,
  ariaLabel,
  disableEmpty = false,
}: {
  value: string;
  onChange: (next: string) => void;
  onSave: () => void;
  buttonClassName: string;
  ariaLabel?: string;
  disableEmpty?: boolean;
}) {
  const { t } = useI18n();
  return (
    <div className="flex gap-1.5">
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-label={ariaLabel}
        placeholder="C:\...\Path of Exile 2\logs\Client.txt"
        className="min-w-0 flex-1 rounded border border-[#321d1f] bg-[#080405] px-2 py-1 font-mono text-[10.5px] text-[#dcd1c7] placeholder:text-[#665651] focus:border-[#dfba78] focus:outline-none"
      />
      <button
        type="button"
        className={buttonClassName}
        disabled={disableEmpty && !value.trim()}
        onClick={onSave}
      >
        {t("common.set")}
      </button>
    </div>
  );
}

export function OpacityRangeInput({
  opacity,
  onChange,
}: {
  opacity: number;
  onChange: (next: number) => void;
}) {
  return (
    <input
      type="range"
      min={0.4}
      max={1}
      step={0.02}
      value={opacity}
      onChange={(e) => onChange(parseFloat(e.target.value))}
      className="w-full cursor-pointer accent-[#dfba78]"
    />
  );
}

function formatClientLogSummary(
  clientLog: ClientLogState | null,
  t: ReturnType<typeof useI18n>["t"]
): string {
  if (!clientLog?.zone) return t("overlay.log_readonly");
  const area = clientLog.area_level ? ` (${t("overlay.area_level", { n: clientLog.area_level })})` : "";
  const char = clientLog.character_level
    ? ` · ${clientLog.character_name}, ${t("overlay.level", { n: clientLog.character_level })}`
    : "";
  return `${clientLog.zone}${area}${char}`;
}

async function pollDrawerKeyUntil(
  refresh: () => Promise<OverlayStateResponse>,
  wanted: string,
  attemptsLeft: number
): Promise<boolean> {
  if (attemptsLeft <= 0) return false;
  await new Promise((r) => window.setTimeout(r, 200));
  const current = await refresh();
  if (current.drawer_key === wanted) return true;
  return pollDrawerKeyUntil(refresh, wanted, attemptsLeft - 1);
}

function ClientLogSettingsCard({
  clientLog,
  logPath,
  onLogPathChange,
  onSavePath,
}: {
  clientLog: ClientLogState | null;
  logPath: string;
  onLogPathChange: (v: string) => void;
  onSavePath: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="rounded border border-[#3a1e20] bg-[#090607] p-4 text-xs">
      <div className="flex items-center justify-between">
        <span className="flex items-center gap-1.5 text-sm font-semibold text-[#f3e9dc]">
          <MapPin className="h-4 w-4 text-[#dfba78]" />
          {t("overlay.log_title")}
        </span>
        <span className={clientLog?.found ? "text-emerald-300" : "text-[#9c8985]"}>
          {t(clientLog?.found ? "overlay.connected" : "overlay.not_found")}
        </span>
      </div>
      <p className="mt-1 mb-2 text-[#9c8985]">{formatClientLogSummary(clientLog, t)}</p>
      <ClientLogPathInputRow
        value={logPath}
        onChange={onLogPathChange}
        onSave={onSavePath}
        buttonClassName={BUTTON}
        ariaLabel={t("overlay.log_path")}
        disableEmpty
      />
    </div>
  );
}

function OverlayPrefsCard({
  prefs,
  running,
  drawerKey,
  capturing,
  onToggleOverlay,
  onSavePatch,
  onOpacityChange,
  onToggleCapture,
  onResetKey,
}: {
  prefs: OverlayPreferences;
  running: boolean;
  drawerKey: string;
  capturing: boolean;
  onToggleOverlay: () => void;
  onSavePatch: (patch: Partial<OverlayPreferences>) => void;
  onOpacityChange: (opacity: number) => void;
  onToggleCapture: () => void;
  onResetKey: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="space-y-3 rounded border border-[#3a1e20] bg-[#090607] p-4 text-xs text-[#d6c9bf]">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-semibold text-[#f3e9dc]">{t("overlay.settings_title")}</span>
        <button
          type="button"
          className={`${BUTTON} inline-flex items-center gap-1`}
          onClick={onToggleOverlay}
        >
          <PanelRightOpen className="h-3 w-3" />
          {t(running ? "overlay.quit" : "overlay.open")}
        </button>
      </div>
      <label className="flex cursor-pointer items-center justify-between gap-2">
        {t("overlay.auto_hide")}
        <input
          type="checkbox"
          checked={prefs.auto_hide_outside_poe2}
          onChange={(e) => onSavePatch({ auto_hide_outside_poe2: e.target.checked })}
          className="accent-[#dfba78]"
        />
      </label>
      <label className={`flex items-center justify-between gap-2 ${running ? "cursor-pointer" : "opacity-50"}`}>
        {t("overlay.lock_label")}
        <input
          type="checkbox"
          disabled={!running}
          checked={running && prefs.click_through}
          onChange={(e) => onSavePatch({ click_through: e.target.checked })}
          className="accent-[#dfba78]"
        />
      </label>
      <label className="block">
        <span className="mb-1 flex justify-between">
          {t("overlay.opacity")}
          <span className="font-mono text-[#dfba78]">{Math.round(prefs.opacity * 100)}%</span>
        </span>
        <OpacityRangeInput opacity={prefs.opacity} onChange={onOpacityChange} />
      </label>
      <div className="flex items-center justify-between gap-2">
        <span>{t("overlay.drawer_key")}</span>
        <span className="flex gap-1.5">
          <button
            type="button"
            className={`${BUTTON} font-mono`}
            disabled={!running}
            title={t("overlay.key_tip")}
            onClick={onToggleCapture}
          >
            {capturing ? t("overlay.press_key") : drawerKey}
          </button>
          {drawerKey !== '"' && (
            <button type="button" className={BUTTON} disabled={!running} onClick={onResetKey}>
              {t("common.reset")}
            </button>
          )}
        </span>
      </div>
      {!running && <p className="text-[11px] text-[#8a7672]">{t("overlay.open_first")}</p>}
    </div>
  );
}

function useOverlayPolledState() {
  const [prefs, setPrefs] = useState<OverlayPreferences | null>(null);
  const [clientLog, setClientLog] = useState<ClientLogState | null>(null);
  const [running, setRunning] = useState(false);
  const [drawerKey, setDrawerKey] = useState('"');
  const [logPath, setLogPath] = useState("");
  const [notice, setNotice] = useState("");
  const opacityTimer = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    const s = await getOverlayState();
    if (opacityTimer.current === null) setPrefs(s.preferences);
    setClientLog(s.client_log);
    setRunning(s.overlay_running);
    setDrawerKey(s.drawer_key);
    return s;
  }, []);

  useEffect(() => {
    refresh()
      .then((s) => setLogPath(s.client_log.log_path || ""))
      .catch(() => setNotice(translate("err.load_settings")));
    const timer = window.setInterval(() => {
      void refresh().catch(() => null);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  return { prefs, setPrefs, clientLog, setClientLog, running, drawerKey, logPath, setLogPath, notice, setNotice, opacityTimer, refresh };
}

function useOverlayKeyController(
  refresh: () => Promise<OverlayStateResponse>,
  setNotice: (msg: string) => void
) {
  const [capturing, setCapturing] = useState(false);

  const sendKey = useCallback(
    async (cmd: "set_drawer_key" | "reset_drawer_key", wanted: string, payload?: Record<string, unknown>) => {
      try {
        await sendOverlayCommand(cmd, payload);
        const ok = await pollDrawerKeyUntil(refresh, wanted, 10);
        setNotice(ok ? translate("overlay.key_set", { key: wanted }) : translate("overlay.key_refused"));
      } catch (err) {
        setNotice(errorText("err.key", err));
      }
    },
    [refresh, setNotice]
  );

  const onCapturedKey = useCallback(
    (key: DrawerHotkey) => {
      setCapturing(false);
      void sendKey("set_drawer_key", key.label, { ...key });
    },
    [sendKey]
  );
  const cancelCapture = useCallback(() => setCapturing(false), []);
  useHotkeyCaptureListener(capturing, cancelCapture, onCapturedKey);

  return { capturing, setCapturing, sendKey };
}

function useOverlayActions(state: ReturnType<typeof useOverlayPolledState>) {
  const { setPrefs, setClientLog, setNotice, opacityTimer } = state;

  const save = useCallback(
    async (patch: Partial<OverlayPreferences> & { client_txt_path?: string }) => {
      setNotice("");
      try {
        const res = await updateOverlayConfig(patch);
        setPrefs(res.preferences);
        setClientLog(res.client_log);
        if (patch.client_txt_path !== undefined) {
          setNotice(translate(res.client_log.found ? "overlay.log_connected" : "overlay.log_missing"));
        }
      } catch (err) {
        setNotice(errorText("err.save", err));
      }
    },
    [setClientLog, setNotice, setPrefs]
  );

  const changeOpacity = (opacity: number) => {
    setPrefs((p) => (p ? { ...p, opacity } : p));
    if (opacityTimer.current !== null) window.clearTimeout(opacityTimer.current);
    opacityTimer.current = window.setTimeout(() => {
      opacityTimer.current = null;
      void save({ opacity });
    }, 180);
  };

  const toggleOverlay = async () => {
    try {
      if (state.running) await sendOverlayCommand("quit");
      else setNotice(serverText((await launchInGameOverlay()).message));
    } catch (err) {
      setNotice(errorText("err.overlay_response", err));
    }
  };

  return { save, changeOpacity, toggleOverlay };
}

/** The overlay's "Build & HUD" settings: the Client.txt tracker and the overlay window itself. */
export default function OverlaySettingsPanel() {
  const state = useOverlayPolledState();
  const { capturing, setCapturing, sendKey } = useOverlayKeyController(state.refresh, state.setNotice);
  const { save, changeOpacity, toggleOverlay } = useOverlayActions(state);

  return (
    <>
      <ClientLogSettingsCard
        clientLog={state.clientLog}
        logPath={state.logPath}
        onLogPathChange={state.setLogPath}
        onSavePath={() => void save({ client_txt_path: state.logPath.trim() })}
      />
      {state.prefs && (
        <OverlayPrefsCard
          prefs={state.prefs}
          running={state.running}
          drawerKey={state.drawerKey}
          capturing={capturing}
          onToggleOverlay={() => void toggleOverlay()}
          onSavePatch={(patch) => void save(patch)}
          onOpacityChange={changeOpacity}
          onToggleCapture={() => setCapturing((v) => !v)}
          onResetKey={() => void sendKey("reset_drawer_key", '"')}
        />
      )}
      {state.notice && <p className="text-xs text-[#e9cf94]">{state.notice}</p>}
    </>
  );
}
