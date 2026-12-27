"use client";

import {
  type Dispatch,
  type RefObject,
  type SetStateAction,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  BookOpen,
  ClipboardPaste,
  GripVertical,
  Loader2,
  Plus,
  RotateCcw,
  Shield,
  X,
} from "lucide-react";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { errorText } from "@/lib/translate";
import {
  type AttachedBuildElement,
  type BuildGuide,
  type ItemRating,
  type MobalyticsItem,
  type SquireSkill,
  deleteBuildGuide,
  deleteSquireItem,
  getBuildGuide,
  getSavedItemRatings,
  getSquireGear,
  rateEquippedItems,
  resetSquireGear,
  setBuildGuideStage,
  setSquireItem,
  setSquireSkills,
  uploadBuildGuide,
} from "@/lib/api";
import { RuneSocketPip, ratingColors, splitMods } from "./ItemHoverCard";
import {
  DRAG_MIME,
  ErrorAlertBanner,
  ModalDialogFrame,
  toItemElement,
} from "./MobalyticsPanel";

export const WEAPON_SETS = [
  { set: 1, suffix: "", label: "I" },
  { set: 2, suffix: "Swap", label: "II" },
  { set: 3, suffix: "Set3", label: "III" },
];

const NO_RATINGS: Record<string, ItemRating> = {};
export const RatingsContext = createContext(NO_RATINGS);
export const SelectedContext = createContext<string | null>(null);
export const LocNameContext = createContext<(name: string) => string>((n) => n);

function isFlaskOrCharmSlot(slot: string): boolean {
  return slot.startsWith("flask") || slot.startsWith("charm");
}

function rarityBorder(item?: MobalyticsItem): string {
  if (!item) return "border-[#2a232d]/80 bg-[#0d0a0f]/70";
  if (item.is_unique) {
    return "border-[#c96a2b] bg-gradient-to-b from-[#23140b] to-[#110a07] shadow-[inset_0_0_24px_rgba(201,106,43,0.18)] hover:border-[#f08b43]";
  }
  if (isFlaskOrCharmSlot(item.slot)) {
    return "border-[#5d68b8] bg-gradient-to-b from-[#131424] to-[#0a0a12] shadow-[inset_0_0_20px_rgba(93,104,184,0.16)] hover:border-[#8592f0]";
  }
  return "border-[#d4b24c]/85 bg-gradient-to-b from-[#1d180e] to-[#0e0c09] shadow-[inset_0_0_24px_rgba(212,178,76,0.14)] hover:border-[#f3d46d]";
}

function emptySlotCursorClass(hasEmptyAction: boolean): string {
  return hasEmptyAction
    ? "cursor-pointer opacity-75 hover:border-[#dfba78]/70 hover:opacity-100"
    : "opacity-55";
}

function slotCursorClass(hasItem: boolean, hasEmptyAction: boolean, selected: boolean): string {
  if (!hasItem) return emptySlotCursorClass(hasEmptyAction);
  const base = "cursor-pointer active:cursor-grabbing";
  return selected ? `${base} ring-2 ring-[#f3d46d]` : base;
}

function stageLabels(stages: string[]): string[] {
  const short = stages.map((name) => name.split(" - ")[0].trim());
  const allDistinctNonEmpty = new Set(short).size === stages.length && short.every(Boolean);
  return allDistinctNonEmpty ? short : stages;
}

function socketPipRuneName(idx: number, filledSockets: number, runes: string[], locName: (s: string) => string) {
  if (idx >= filledSockets) return { filled: false, runeText: undefined, accent: undefined };
  const raw = runes[idx];
  return { filled: true, runeText: locName(raw ? raw : ""), accent: raw };
}

function SlotSocketsColumn({
  socketInfo,
  locName,
}: {
  socketInfo: ReturnType<typeof splitMods>;
  locName: (s: string) => string;
}) {
  if (socketInfo.totalSockets <= 0) return null;
  return (
    <div className="pointer-events-none absolute left-1.5 top-1.5 z-10 flex flex-col gap-1">
      {Array.from({ length: Math.min(socketInfo.totalSockets, 4) }).map((_, idx) => {
        const pip = socketPipRuneName(idx, socketInfo.filledSockets, socketInfo.runes, locName);
        return (
          <RuneSocketPip key={idx} rune={pip.runeText} accentOf={pip.accent} filled={pip.filled} size="sm" />
        );
      })}
    </div>
  );
}

function SlotItemVisual({
  item,
  imgClass,
  locName,
}: {
  item: MobalyticsItem;
  imgClass: string;
  locName: (s: string) => string;
}) {
  const socketInfo = splitMods(item);
  const nameTone = item.is_unique ? "text-[#f29f4b]" : "text-[#f2de9b]";
  return (
    <>
      <SlotSocketsColumn socketInfo={socketInfo} locName={locName} />
      <GripVertical className="pointer-events-none absolute right-1 top-1 h-3 w-3 text-white/30 opacity-0 transition group-hover:opacity-100" />
      {item.icon_url ? (
        <img
          src={item.icon_url}
          alt={locName(item.name)}
          className={`object-contain drop-shadow-[0_4px_12px_rgba(0,0,0,0.85)] ${imgClass}`}
          loading="lazy"
        />
      ) : (
        <Shield className="h-7 w-7 text-[#786062]" />
      )}
      <div className="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/90 via-black/60 to-transparent px-1.5 pb-1 pt-3 text-center">
        <div className={`truncate text-[10px] font-semibold leading-tight ${nameTone}`}>
          {locName(item.name)}
        </div>
      </div>
    </>
  );
}

export interface SlotBoxProps {
  item?: MobalyticsItem;
  label: string;
  className?: string;
  imgClass?: string;
  dragPrefix?: string;
  onSelect: (clicked: { item: MobalyticsItem; box: DOMRect }) => void;
  onClickEmpty?: () => void;
  onHover: (item: MobalyticsItem | null, box?: DOMRect) => void;
}

function lookupSlotRating(
  item: MobalyticsItem | undefined,
  dragPrefix: string | undefined,
  ratings: Record<string, ItemRating>
): string | null {
  if (!item || dragPrefix) return null;
  const entry = ratings[item.slot];
  return entry ? entry.rating : null;
}

function startItemDrag(
  e: React.DragEvent,
  item: MobalyticsItem | undefined,
  dragPrefix: string | undefined,
  onHover: (item: MobalyticsItem | null) => void
): void {
  if (!item) return;
  e.dataTransfer.setData(DRAG_MIME, JSON.stringify(toItemElement(item, dragPrefix)));
  e.dataTransfer.effectAllowed = "copy";
  onHover(null);
}

function dispatchSlotClick(
  e: React.MouseEvent<HTMLDivElement>,
  item: MobalyticsItem | undefined,
  onSelect: (clicked: { item: MobalyticsItem; box: DOMRect }) => void,
  onClickEmpty?: () => void
): void {
  if (item) onSelect({ item, box: e.currentTarget.getBoundingClientRect() });
  else onClickEmpty?.();
}

function isSlotSelected(item: MobalyticsItem | undefined, selectedSlot: string | null): boolean {
  if (!item) return false;
  return selectedSlot === item.slot;
}

export function SlotBox({
  item,
  label,
  className = "",
  imgClass = "max-h-[82%] max-w-[82%]",
  dragPrefix,
  onSelect,
  onClickEmpty,
  onHover,
}: SlotBoxProps) {
  const ratings = useContext(RatingsContext);
  const locName = useContext(LocNameContext);
  const selectedSlot = useContext(SelectedContext);
  const { ts } = useI18n();
  const rating = lookupSlotRating(item, dragPrefix, ratings);
  const selected = isSlotSelected(item, selectedSlot);
  const hasItem = Boolean(item);

  return (
    <div
      draggable={hasItem}
      onDragStart={(e) => startItemDrag(e, item, dragPrefix, onHover)}
      onClick={(e) => dispatchSlotClick(e, item, onSelect, onClickEmpty)}
      onMouseEnter={(e) => onHover(item ?? null, e.currentTarget.getBoundingClientRect())}
      onMouseLeave={() => onHover(null)}
      className={`group relative flex flex-col items-center justify-center rounded-sm border transition ${rarityBorder(
        item
      )} ${slotCursorClass(hasItem, Boolean(onClickEmpty), selected)} ${className}`}
    >
      {rating && (
        <span
          className="pointer-events-none absolute -top-2 left-1/2 z-20 -translate-x-1/2 whitespace-nowrap rounded-full px-1.5 py-px text-[8px] font-bold uppercase tracking-wide"
          style={ratingColors(rating)}
        >
          {ts(rating)}
        </span>
      )}
      {item ? (
        <SlotItemVisual item={item} imgClass={imgClass} locName={locName} />
      ) : (
        <span className="text-[10px] text-[#5e515c]">{label}</span>
      )}
    </div>
  );
}

const bySlotName = (rated: ItemRating[]) => Object.fromEntries(rated.map((r) => [r.slot, r]));
const runningRatings = new WeakMap<MobalyticsItem[], Promise<ItemRating[]>>();

async function fetchSavedRatingsOrNull(sessionId: string): Promise<ItemRating[] | null> {
  try {
    return await getSavedItemRatings(sessionId);
  } catch {
    return null;
  }
}

async function awaitLatestRatings(
  running: Promise<ItemRating[]>,
  isCurrent: () => boolean,
  callbacks: { onRated: (map: Record<string, ItemRating>) => void; onError: (msg: string) => void; onDone: () => void }
): Promise<void> {
  try {
    const rated = await running;
    if (isCurrent()) callbacks.onRated(bySlotName(rated));
  } catch (err) {
    if (isCurrent()) callbacks.onError(errorText("err.rate", err));
  } finally {
    callbacks.onDone();
  }
}

function applySavedIfCurrent(
  saved: ItemRating[] | null,
  isCurrent: () => boolean,
  onSaved: (map: Record<string, ItemRating>) => void
): void {
  if (saved && isCurrent()) onSaved(bySlotName(saved));
}

function syncRatingsForSession(
  sessionId: string | null,
  items: MobalyticsItem[],
  isCurrent: () => boolean,
  handlers: {
    showRatings: (running: Promise<ItemRating[]>) => Promise<void>;
    onSaved: (map: Record<string, ItemRating>) => void;
  }
): void {
  if (!sessionId) return;
  const running = runningRatings.get(items);
  if (running) {
    void handlers.showRatings(running);
    return;
  }
  void fetchSavedRatingsOrNull(sessionId).then((saved) => applySavedIfCurrent(saved, isCurrent, handlers.onSaved));
}

export function useEquippedRatings(items: MobalyticsItem[], sessionId: string | null) {
  const [ratings, setRatings] = useState(NO_RATINGS);
  const [rating, setRating] = useState(false);
  const [ratingError, setRatingError] = useState<string | null>(null);
  const requestRef = useRef(0);

  const showRatings = useCallback((running: Promise<ItemRating[]>) => {
    const request = ++requestRef.current;
    const isCurrent = () => request === requestRef.current;
    setRating(true);
    setRatingError(null);
    return awaitLatestRatings(running, isCurrent, {
      onRated: setRatings,
      onError: setRatingError,
      onDone: () => { if (isCurrent()) setRating(false); },
    });
  }, []);

  useEffect(() => {
    const request = ++requestRef.current;
    setRatings(NO_RATINGS);
    setRating(false);
    setRatingError(null);
    syncRatingsForSession(sessionId, items, () => request === requestRef.current, { showRatings, onSaved: setRatings });
  }, [items, sessionId, showRatings]);

  const rateItems = () => {
    if (!sessionId) return;
    const running = rateEquippedItems(sessionId).finally(() => runningRatings.delete(items));
    runningRatings.set(items, running);
    void showRatings(running);
  };

  return { ratings, rating, ratingError, setRatingError, rateItems };
}

interface SquirePayload {
  items?: MobalyticsItem[];
  skills?: SquireSkill[];
  has_overrides?: boolean;
  available?: boolean;
}

async function fetchSquireOrEmpty(sessionId: string): Promise<SquirePayload> {
  try {
    return await getSquireGear(sessionId);
  } catch {
    return {};
  }
}

function loadSquireWhenSessionPresent(
  sessionId: string | null,
  isCurrent: () => boolean,
  applySquireState: (state: SquirePayload) => void
): void {
  if (!sessionId) {
    applySquireState({});
    return;
  }
  void fetchSquireOrEmpty(sessionId).then((state) => {
    if (isCurrent()) applySquireState(state);
  });
}

function useSquireSyncEffect(
  sessionId: string | null,
  items: MobalyticsItem[],
  variantIdx: number,
  callbacks: { resetUi: () => void; applySquireState: (state: SquirePayload) => void }
) {
  const prevSessionIdRef = useRef<string | null>(null);
  const cbRef = useRef(callbacks);
  cbRef.current = callbacks;

  useEffect(() => {
    let current = true;
    cbRef.current.resetUi();
    if (prevSessionIdRef.current !== sessionId) {
      prevSessionIdRef.current = sessionId;
      cbRef.current.applySquireState({});
    }
    loadSquireWhenSessionPresent(sessionId, () => current, (s) => cbRef.current.applySquireState(s));
    return () => {
      current = false;
    };
  }, [items, sessionId, variantIdx]);
}

function useSquireEscapeDismiss(slot: string | null, onClose: () => void): void {
  useEffect(() => {
    if (slot === null) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [slot, onClose]);
}

export function useSquireController(
  sessionId: string | null,
  items: MobalyticsItem[],
  variantIdx: number,
  onForceCharacterView: () => void
) {
  const [squireItems, setSquireItems] = useState<MobalyticsItem[]>([]);
  const [squireSkills, setSquireSkillsState] = useState<SquireSkill[]>([]);
  const [squireHasOverrides, setSquireHasOverrides] = useState(false);
  const [squireAvailable, setSquireAvailable] = useState(false);
  const [squirePasteSlot, setSquirePasteSlot] = useState<string | null>(null);
  const [squireRawText, setSquireRawText] = useState("");
  const [squireBusy, setSquireBusy] = useState(false);
  const [squireError, setSquireError] = useState<string | null>(null);
  const [selectedSquire, setSelectedSquire] = useState<MobalyticsItem | null>(null);

  const applySquireState = useCallback(
    (state: SquirePayload) => {
      setSquireItems(state.items ? state.items : []);
      setSquireSkillsState(state.skills ? state.skills : []);
      setSquireHasOverrides(Boolean(state.has_overrides));
      const avail = Boolean(state.available);
      setSquireAvailable(avail);
      if (!avail) onForceCharacterView();
    },
    [onForceCharacterView]
  );

  const resetUi = useCallback(() => {
    setSelectedSquire(null);
    setSquirePasteSlot(null);
    setSquireRawText("");
    setSquireError(null);
  }, []);

  useSquireSyncEffect(sessionId, items, variantIdx, { resetUi, applySquireState });
  const closePaste = useCallback(() => setSquirePasteSlot(null), []);
  useSquireEscapeDismiss(squirePasteSlot, closePaste);

  const openPaste = useCallback((slot: string) => {
    setSquireError(null);
    setSquireRawText("");
    setSquirePasteSlot(slot);
  }, []);

  return { squireItems, squireSkills, squireHasOverrides, squireAvailable, squirePasteSlot, setSquirePasteSlot, squireRawText, setSquireRawText, squireBusy, setSquireBusy, squireError, setSquireError, selectedSquire, setSelectedSquire, applySquireState, openPaste };
}

async function runGuardedSquireTask<T>(
  sessionId: string | null,
  squire: ReturnType<typeof useSquireController>,
  task: (sid: string) => Promise<T>
): Promise<T | null> {
  if (!sessionId || squire.squireBusy) return null;
  squire.setSquireBusy(true);
  squire.setSquireError(null);
  try {
    return await task(sessionId);
  } catch (err) {
    squire.setSquireError(errorText("err.squire", err));
    return null;
  } finally {
    squire.setSquireBusy(false);
  }
}

async function runEquipSquire(
  sessionId: string | null,
  squire: ReturnType<typeof useSquireController>
): Promise<void> {
  const trimmed = squire.squireRawText.trim();
  if (!trimmed) return;
  const slotOverride = squire.squirePasteSlot ? squire.squirePasteSlot : undefined;
  const res = await runGuardedSquireTask(sessionId, squire, (sid) => setSquireItem(sid, trimmed, slotOverride));
  if (!res) return;
  squire.applySquireState(res);
  squire.setSelectedSquire(res.item);
  squire.setSquireRawText("");
  squire.setSquirePasteSlot(null);
}

async function runRemoveSquire(
  sessionId: string | null,
  squire: ReturnType<typeof useSquireController>,
  slot: string
): Promise<void> {
  const state = await runGuardedSquireTask(sessionId, squire, (sid) => deleteSquireItem(sid, slot));
  if (!state) return;
  squire.applySquireState(state);
  if (squire.selectedSquire?.slot === slot) squire.setSelectedSquire(null);
}

async function runResetSquire(
  sessionId: string | null,
  squire: ReturnType<typeof useSquireController>
): Promise<void> {
  const state = await runGuardedSquireTask(sessionId, squire, (sid) => resetSquireGear(sid));
  if (!state) return;
  squire.applySquireState(state);
  squire.setSelectedSquire(null);
}

async function runSaveSquireSkills(
  sessionId: string | null,
  squire: ReturnType<typeof useSquireController>,
  next: SquireSkill[]
): Promise<boolean> {
  const state = await runGuardedSquireTask(sessionId, squire, (sid) => setSquireSkills(sid, next));
  if (!state) return false;
  squire.applySquireState(state);
  return true;
}

export function useSquireMutations(
  sessionId: string | null,
  squire: ReturnType<typeof useSquireController>
) {
  return {
    handleEquipSquire: () => runEquipSquire(sessionId, squire),
    handleRemoveSquire: (slot: string) => runRemoveSquire(sessionId, squire, slot),
    handleResetSquire: () => runResetSquire(sessionId, squire),
    handleSaveSkills: (next: SquireSkill[]) => runSaveSquireSkills(sessionId, squire, next),
  };
}

function ActiveBuildGuideChip({
  guide,
  guideBusy,
  onChangeGuide,
}: {
  guide: BuildGuide;
  guideBusy: boolean;
  onChangeGuide: (fn: (sid: string) => Promise<BuildGuide | null>) => void;
}) {
  const { t } = useI18n();
  const singleTitle = guide.description ? guide.description : guide.name;
  const stageTitle = guide.stages[guide.stage] ? guide.stages[guide.stage] : guide.name;
  return (
    <span className="inline-flex max-w-full items-center gap-1.5 rounded border border-[#33241a] px-2 py-1 text-[11px]">
      <BookOpen className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
      {guide.stages.length > 1 ? (
        <select
          value={guide.stage}
          disabled={guideBusy}
          onChange={(e) => {
            const stage = Number(e.target.value);
            onChangeGuide((sid) => setBuildGuideStage(sid, stage));
          }}
          aria-label={t("equip.guide_stage")}
          title={stageTitle}
          className="max-w-[180px] bg-[#0b080c] text-[#d9cdbf] focus:outline-none"
        >
          {stageLabels(guide.stages).map((name, i) => (
            <option key={i} value={i}>
              {name}
            </option>
          ))}
        </select>
      ) : (
        <span className="max-w-[180px] truncate" title={singleTitle}>
          {guide.name}
        </span>
      )}
      <button
        type="button"
        disabled={guideBusy}
        onClick={() => onChangeGuide(deleteBuildGuide)}
        aria-label={t("equip.remove_guide")}
        title={t("equip.remove_guide")}
        className="hover:text-[#f3e9dc]"
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </span>
  );
}

function AddBuildGuideButton({
  guideBusy,
  sessionId,
  onClick,
}: {
  guideBusy: boolean;
  sessionId: string | null;
  onClick: () => void;
}) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={guideBusy || !sessionId}
      className="inline-flex items-center gap-1 rounded border border-[#5c4527] bg-[#18110a] px-2 py-0.5 text-[11px] font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
      title={t("equip.add_guide_tip")}
    >
      {guideBusy ? <Loader2 className="h-3 w-3 animate-spin" /> : <BookOpen className="h-3 w-3" />}
      {t("equip.add_guide")}
    </button>
  );
}

export function BuildGuideControls({
  guide,
  guideBusy,
  sessionId,
  fileRef,
  onChangeGuide,
}: {
  guide: BuildGuide | null;
  guideBusy: boolean;
  sessionId: string | null;
  fileRef: RefObject<HTMLInputElement | null>;
  onChangeGuide: (fn: (sid: string) => Promise<BuildGuide | null>) => void;
}) {
  return (
    <>
      <input
        ref={fileRef}
        type="file"
        accept=".build,.zip,.json"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) onChangeGuide((sid) => uploadBuildGuide(sid, file));
        }}
      />
      {guide ? (
        <ActiveBuildGuideChip guide={guide} guideBusy={guideBusy} onChangeGuide={onChangeGuide} />
      ) : (
        <AddBuildGuideButton guideBusy={guideBusy} sessionId={sessionId} onClick={() => fileRef.current?.click()} />
      )}
    </>
  );
}

export function ViewModeSwitch({
  view,
  squireCount,
  onSelectView,
}: {
  view: "character" | "squire";
  squireCount: number;
  onSelectView: (next: "character" | "squire") => void;
}) {
  const { t } = useI18n();
  const countSuffix = squireCount > 0 ? ` (${squireCount}/6)` : "";
  const activeCls = "bg-[#2a1b10] text-[#f3dca4]";
  const idleCls = "text-[#9c8985] hover:text-[#f3e9dc]";
  return (
    <div className="inline-flex rounded border border-[#3a2618] bg-[#0e090a] p-0.5 text-[11px]">
      <button
        type="button"
        onClick={() => onSelectView("character")}
        className={`rounded-sm px-2 py-0.5 font-medium transition ${view === "character" ? activeCls : idleCls}`}
      >
        {t("equip.character")}
      </button>
      <button
        type="button"
        onClick={() => onSelectView("squire")}
        className={`rounded-sm px-2 py-0.5 font-medium transition ${view === "squire" ? activeCls : idleCls}`}
      >
        {t("equip.squire")}
        {countSuffix}
      </button>
    </div>
  );
}

export function SquireToolbarActions({
  sessionId,
  hasOverrides,
  busy,
  onOpenPaste,
  onReset,
}: {
  sessionId: string | null;
  hasOverrides: boolean;
  busy: boolean;
  onOpenPaste: () => void;
  onReset: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <span>{t("equip.squire_hint")}</span>
      <button
        type="button"
        onClick={onOpenPaste}
        disabled={!sessionId}
        className="inline-flex items-center gap-1 rounded border border-[#5c4527] bg-[#18110a] px-2 py-0.5 text-[11px] font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
      >
        <ClipboardPaste className="h-3 w-3" />
        {t("equip.squire_paste")}
      </button>
      {hasOverrides && (
        <button
          type="button"
          onClick={onReset}
          disabled={busy || !sessionId}
          className="inline-flex items-center gap-1 rounded border border-[#3a2618] bg-[#120d0e] px-2 py-0.5 text-[11px] font-medium text-[#d9cdbf] transition hover:border-[#dfba78] disabled:opacity-50"
        >
          <RotateCcw className="h-3 w-3" />
          {t("equip.squire_reset")}
        </button>
      )}
    </>
  );
}

const SQUIRE_SLOTS: { key: string; label: string; cls: string }[] = [
  { key: "mainHand", label: "Main Hand", cls: "col-start-1 row-start-1 row-span-2" },
  { key: "helmet", label: "Helmet", cls: "col-start-2 row-start-1" },
  { key: "offHand", label: "Off Hand", cls: "col-start-3 row-start-1 row-span-2" },
  { key: "body", label: "Body Armour", cls: "col-start-2 row-start-2 row-span-2" },
  { key: "gloves", label: "Gloves", cls: "col-start-1 row-start-3" },
  { key: "boots", label: "Boots", cls: "col-start-3 row-start-3" },
];

function SelectedSquireActions({
  selectedSquire,
  busy,
  locName,
  onAsk,
  onReplace,
  onRemove,
}: {
  selectedSquire: MobalyticsItem;
  busy: boolean;
  locName: (s: string) => string;
  onAsk: () => void;
  onReplace: () => void;
  onRemove: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="mt-2.5 flex flex-wrap items-center justify-center gap-2 border-t border-[#241316] pt-2 text-[11px]">
      <span className="max-w-[180px] truncate font-medium text-[#f2de9b]">{locName(selectedSquire.name)}</span>
      <button
        type="button"
        onClick={onAsk}
        className="rounded border border-[#5c4527] bg-[#18110a] px-2 py-0.5 text-[#dfba78] transition hover:border-[#dfba78]"
      >
        {t("equip.squire_ask")}
      </button>
      <button
        type="button"
        onClick={onReplace}
        className="rounded border border-[#3a2618] bg-[#120d0e] px-2 py-0.5 text-[#d9cdbf] transition hover:border-[#dfba78]"
      >
        {t("equip.squire_replace")}
      </button>
      <button
        type="button"
        disabled={busy}
        onClick={onRemove}
        className="rounded border border-[#6e2424] bg-[#1c0c0d] px-2 py-0.5 text-[#f2a7a7] transition hover:border-[#c94a4a] disabled:opacity-50"
      >
        {t("equip.squire_remove")}
      </button>
    </div>
  );
}

function clampIntInput(raw: string, min: number, max: number, fallback: number): number {
  const num = Number(raw);
  return Math.max(min, Math.min(max, num ? num : fallback));
}

function canAddSquireGem(busy: boolean, name: string, sessionId: string | null): boolean {
  if (busy || !sessionId) return false;
  return Boolean(name.trim());
}

function parseGemKind(value: string): "skill" | "support" {
  return value === "support" ? "support" : "skill";
}

function GemNumberInput({
  min,
  max,
  value,
  title,
  fallback,
  onChange,
}: {
  min: number;
  max: number;
  value: number;
  title: string;
  fallback: number;
  onChange: (next: number) => void;
}) {
  return (
    <input
      type="number"
      min={min}
      max={max}
      value={value}
      onChange={(e) => onChange(clampIntInput(e.target.value, min, max, fallback))}
      title={title}
      className="w-10 rounded border border-[#3a2618] bg-[#070506] px-1 py-1 font-mono text-[10px] text-[#f3e9dc] focus:border-[#dfba78] focus:outline-none"
    />
  );
}

function AddSquireGemForm({
  sessionId,
  busy,
  resetKey,
  onAdd,
}: {
  sessionId: string | null;
  busy: boolean;
  resetKey: unknown;
  onAdd: (gem: SquireSkill) => Promise<boolean>;
}) {
  const { t } = useI18n();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"skill" | "support">("skill");
  const [level, setLevel] = useState(20);
  const [quality, setQuality] = useState(0);

  useEffect(() => {
    setName("");
  }, [sessionId, resetKey]);

  const submit = async () => {
    const trimmed = name.trim();
    if (!trimmed) return;
    if (await onAdd({ name: trimmed, kind, level, quality })) setName("");
  };

  return (
    <div className="flex items-center gap-1">
      <select
        value={kind}
        onChange={(e) => setKind(parseGemKind(e.target.value))}
        className="rounded border border-[#3a2618] bg-[#070506] px-1 py-1 text-[10px] text-[#f3e9dc] focus:border-[#dfba78] focus:outline-none"
      >
        <option value="skill">{t("equip.squire_kind_skill")}</option>
        <option value="support">{t("equip.squire_kind_support")}</option>
      </select>
      <input
        type="text"
        value={name}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") void submit();
        }}
        placeholder={t("equip.squire_skill_placeholder")}
        className="min-w-0 flex-1 rounded border border-[#3a2618] bg-[#070506] px-1.5 py-1 text-[10px] text-[#f3e9dc] placeholder:text-[#695552] focus:border-[#dfba78] focus:outline-none"
      />
      <GemNumberInput min={1} max={40} value={level} fallback={20} title="Level" onChange={setLevel} />
      <GemNumberInput min={0} max={30} value={quality} fallback={0} title="Quality %" onChange={setQuality} />
      <button
        type="button"
        disabled={!canAddSquireGem(busy, name, sessionId)}
        onClick={() => void submit()}
        className="rounded border border-[#5c4527] bg-[#18110a] p-1 text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
        aria-label="Add gem"
      >
        <Plus className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

function SquireGemRowItem({
  gem,
  busy,
  onRemove,
}: {
  gem: SquireSkill;
  busy: boolean;
  onRemove: () => void;
}) {
  const { t } = useI18n();
  const isSupport = gem.kind === "support";
  const badgeTone = isSupport ? "bg-[#1a2433] text-[#8ab4f8]" : "bg-[#2a1f10] text-[#f3dca4]";
  return (
    <div className="flex items-center justify-between gap-2 rounded border border-[#2c1d18] bg-[#140d0c] px-2 py-1 text-[11px]">
      <div className="flex min-w-0 items-center gap-1.5">
        <span className={`shrink-0 rounded px-1 py-px text-[9px] font-semibold uppercase ${badgeTone}`}>
          {t(isSupport ? "equip.squire_kind_support" : "equip.squire_kind_skill")}
        </span>
        <span className="truncate text-[#f3e9dc]">{gem.name}</span>
      </div>
      <div className="flex shrink-0 items-center gap-1.5 font-mono text-[10px] text-[#9c8985]">
        <span>
          {gem.level}
          {gem.quality > 0 ? ` / ${gem.quality}%` : ""}
        </span>
        <button
          type="button"
          disabled={busy}
          onClick={onRemove}
          className="text-[#9c8985] hover:text-[#f2a7a7] disabled:opacity-50"
          aria-label={t("equip.squire_remove")}
        >
          <X className="h-3 w-3" />
        </button>
      </div>
    </div>
  );
}

function SquireSkillsCard({
  skills,
  sessionId,
  busy,
  resetKey,
  onSaveSkills,
}: {
  skills: SquireSkill[];
  sessionId: string | null;
  busy: boolean;
  resetKey: unknown;
  onSaveSkills: (next: SquireSkill[]) => Promise<boolean>;
}) {
  const { t } = useI18n();
  return (
    <div className="mx-auto mt-2.5 w-full max-w-[396px] rounded-lg border border-[#3a2618] bg-[#0e090a]/95 px-3 py-2 text-[11px]">
      <div className="mb-1.5 flex items-center justify-between text-[10px] font-medium uppercase tracking-wide text-[#9c8985]">
        <span>{t("equip.squire_skills")}</span>
        <span className="font-mono text-[#dfba78]">{skills.length}/5</span>
      </div>
      {skills.length > 0 && (
        <div className="mb-1.5 space-y-1">
          {skills.map((gem, idx) => (
            <SquireGemRowItem
              key={`${gem.name}-${idx}`}
              gem={gem}
              busy={busy}
              onRemove={() => void onSaveSkills(skills.filter((_, i) => i !== idx))}
            />
          ))}
        </div>
      )}
      {skills.length < 5 && (
        <AddSquireGemForm
          sessionId={sessionId}
          busy={busy}
          resetKey={resetKey}
          onAdd={(gem) => onSaveSkills([...skills, gem])}
        />
      )}
    </div>
  );
}

export function SquireBoardSection({
  boardRef,
  squire,
  mutations,
  sessionId,
  resetKey,
  locName,
  onSelectElement,
  onHover,
}: {
  boardRef: RefObject<HTMLDivElement | null>;
  squire: ReturnType<typeof useSquireController>;
  mutations: ReturnType<typeof useSquireMutations>;
  sessionId: string | null;
  resetKey: unknown;
  locName: (s: string) => string;
  onSelectElement: (el: AttachedBuildElement) => void;
  onHover: (item: MobalyticsItem | null, box?: DOMRect) => void;
}) {
  const { ts } = useI18n();
  const squireBySlot = Object.fromEntries(squire.squireItems.map((it) => [it.slot, it]));
  const sel = squire.selectedSquire;

  return (
    <div className="w-full overflow-x-auto pb-0.5">
      <div
        ref={boardRef}
        className="relative mx-auto w-fit rounded-xl border border-[#2c1517] bg-[#0b080c]/90 px-4 py-3.5 shadow-[0_16px_50px_rgba(0,0,0,0.75)]"
      >
        <div className="grid grid-cols-[112px_124px_112px] grid-rows-[82px_58px_82px] gap-2.5">
          {SQUIRE_SLOTS.map(({ key, label, cls }) => (
            <SlotBox
              key={key}
              item={squireBySlot[key]}
              label={ts(label)}
              dragPrefix="Squire"
              className={cls}
              onSelect={({ item }) =>
                squire.setSelectedSquire((prev) => (prev?.slot === item.slot ? null : item))
              }
              onClickEmpty={() => squire.openPaste(key)}
              onHover={onHover}
            />
          ))}
        </div>
        {sel && (
          <SelectedSquireActions
            selectedSquire={sel}
            busy={squire.squireBusy}
            locName={locName}
            onAsk={() => {
              onSelectElement(toItemElement(sel, "Squire"));
              squire.setSelectedSquire(null);
            }}
            onReplace={() => squire.openPaste(sel.slot)}
            onRemove={() => void mutations.handleRemoveSquire(sel.slot)}
          />
        )}
      </div>
      <SquireSkillsCard
        skills={squire.squireSkills}
        sessionId={sessionId}
        busy={squire.squireBusy}
        resetKey={resetKey}
        onSaveSkills={mutations.handleSaveSkills}
      />
    </div>
  );
}

const SQUIRE_SLOT_LABELS: Record<string, string> = {
  mainHand: "Main Hand",
  offHand: "Off Hand",
  body: "Body Armour",
};

function squirePasteTitle(
  slot: string,
  t: ReturnType<typeof useI18n>["t"],
  ts: ReturnType<typeof useI18n>["ts"]
): string {
  const base = t("equip.squire_paste");
  if (!slot) return base;
  const mapped = SQUIRE_SLOT_LABELS[slot];
  const rawLabel = mapped ? mapped : slot.charAt(0).toUpperCase() + slot.slice(1);
  return `${base} — ${ts(rawLabel)}`;
}

export function SquirePasteModal({
  slot,
  rawText,
  error,
  busy,
  onChangeText,
  onClose,
  onEquip,
}: {
  slot: string;
  rawText: string;
  error: string | null;
  busy: boolean;
  onChangeText: (next: string) => void;
  onClose: () => void;
  onEquip: () => void;
}) {
  const { t, ts } = useI18n();
  return (
    <ModalDialogFrame
      panelClassName="max-w-lg"
      icon={<ClipboardPaste className="h-4 w-4 text-[#dfba78]" />}
      title={squirePasteTitle(slot, t, ts)}
      closeLabel={t("settings.close")}
      onClose={onClose}
      compactHeader
    >
      <div className="space-y-3 p-4">
        <textarea
          value={rawText}
          onChange={(e) => onChangeText(e.target.value)}
          rows={7}
          placeholder={t("equip.squire_paste_placeholder")}
          className="w-full rounded border border-[#3a1e20] bg-[#070506] p-2.5 font-mono text-xs text-[#e6ddd4] placeholder:text-[#695552] focus:border-[#9a2c2c] focus:outline-none"
        />
        <ErrorAlertBanner message={error} compact />
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-[#3a2618] px-3 py-1 text-xs text-[#d9cdbf] hover:border-[#7a5828]"
          >
            {t("settings.close")}
          </button>
          <button
            type="button"
            disabled={busy || !rawText.trim()}
            onClick={onEquip}
            className="inline-flex items-center gap-1.5 rounded border border-[#8c6630] bg-[#2a1b10] px-3 py-1 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78] disabled:opacity-50"
          >
            {busy && <Loader2 className="h-3 w-3 animate-spin" />}
            {t("equip.squire_equip")}
          </button>
        </div>
      </div>
    </ModalDialogFrame>
  );
}

export function weaponSetOfSlot(slot: string): number | undefined {
  return WEAPON_SETS.find(({ suffix }) => new RegExp(`^(main|off)Hand${suffix}$`).test(slot))?.set;
}

function findMatchingWeaponSet(
  sets: typeof WEAPON_SETS,
  targetSet: number | null | undefined
): (typeof WEAPON_SETS)[number] | undefined {
  if (!targetSet) return undefined;
  return sets.find(({ set }) => set === targetSet);
}

function hasWeaponInSet(bySlot: Record<string, MobalyticsItem>, suffix: string): boolean {
  return Boolean(bySlot[`mainHand${suffix}`] || bySlot[`offHand${suffix}`]);
}

function chooseWeaponSetFallback(
  picked: (typeof WEAPON_SETS)[number] | undefined,
  active: (typeof WEAPON_SETS)[number] | undefined,
  firstFilled: (typeof WEAPON_SETS)[number] | undefined
): (typeof WEAPON_SETS)[number] {
  if (picked) return picked;
  if (active) return active;
  return firstFilled ? firstFilled : WEAPON_SETS[0];
}

export function resolveShownWeaponSet(
  bySlot: Record<string, MobalyticsItem>,
  pickedSet: number | null,
  activeWeaponSet?: number
) {
  const filledSets = WEAPON_SETS.filter(({ suffix }) => hasWeaponInSet(bySlot, suffix));
  const picked = findMatchingWeaponSet(WEAPON_SETS, pickedSet);
  const active = findMatchingWeaponSet(filledSets, activeWeaponSet);
  return { filledSets, shownSet: chooseWeaponSetFallback(picked, active, filledSets[0]) };
}

async function resolveChangedBuildGuide(
  changed: BuildGuide | null,
  sessionId: string,
  variantIdx: number
): Promise<BuildGuide | null> {
  if (changed && variantIdx > 0) return getBuildGuide(sessionId, variantIdx);
  return changed;
}

export function useGuideChanger(
  sessionId: string | null,
  variantIdx: number,
  setGuide: Dispatch<SetStateAction<BuildGuide | null>>,
  setRatingError: (msg: string | null) => void
) {
  const [guideBusy, setGuideBusy] = useState(false);
  const changeGuide = async (change: (sid: string) => Promise<BuildGuide | null>) => {
    if (!sessionId || guideBusy) return;
    setGuideBusy(true);
    setRatingError(null);
    try {
      const changed = await change(sessionId);
      setGuide(await resolveChangedBuildGuide(changed, sessionId, variantIdx));
    } catch (err) {
      setRatingError(errorText("err.guide", err));
    } finally {
      setGuideBusy(false);
    }
  };
  return { guideBusy, changeGuide };
}

export function usePaperdollItemNames(
  items: MobalyticsItem[],
  swapItems: MobalyticsItem[] | undefined,
  squireItems: MobalyticsItem[]
) {
  const bySlot = useMemo(
    () => Object.fromEntries([...items, ...(swapItems ?? [])].map((it) => [it.slot, it])),
    [items, swapItems]
  );
  const allItemNames = useMemo(
    () =>
      [...items, ...(swapItems ?? []), ...squireItems]
        .flatMap((it) => [it.name, ...splitMods(it).runes])
        .filter(Boolean),
    [items, swapItems, squireItems]
  );
  const { locName } = useLocalizedGameTexts(allItemNames, []);
  return { bySlot, locName };
}
