"use client";

import { type RefObject } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { useI18n } from "@/lib/i18n";
import {
  type AttachedBuildElement,
  type BuildGuide,
  type ItemRating,
  type MobalyticsItem,
} from "@/lib/api";
import ItemAdvicePopover from "./ItemAdvicePopover";
import ItemHoverCard from "./ItemHoverCard";
import {
  BuildGuideControls,
  SlotBox,
  SquireBoardSection,
  SquirePasteModal,
  SquireToolbarActions,
  ViewModeSwitch,
  WEAPON_SETS,
  resolveShownWeaponSet,
  type useSquireController,
  type useSquireMutations,
  weaponSetOfSlot,
} from "./_EquipmentPaperdollParts";

const FLASK_SLOTS: { key: string; label: string; cls: string }[] = [
  { key: "flask1", label: "Flask 1", cls: "h-[72px] w-[48px]" },
  { key: "charm1", label: "Charm 1", cls: "h-[46px] w-[48px]" },
  { key: "charm2", label: "Charm 2", cls: "h-[46px] w-[48px]" },
  { key: "charm3", label: "Charm 3", cls: "h-[46px] w-[48px]" },
  { key: "flask2", label: "Flask 2", cls: "h-[72px] w-[48px]" },
];

function CharacterUpperGrid({
  bySlot,
  suffix,
  onSelect,
  onHover,
}: {
  bySlot: Record<string, MobalyticsItem>;
  suffix: string;
  onSelect: (clicked: { item: MobalyticsItem; box: DOMRect }) => void;
  onHover: (item: MobalyticsItem | null, box?: DOMRect) => void;
}) {
  const { ts } = useI18n();
  return (
    <div className="grid grid-cols-[96px_48px_112px_48px_96px] grid-rows-[80px_54px_76px_44px] gap-1.5">
      <SlotBox
        item={bySlot[`mainHand${suffix}`]}
        label={ts("Main Hand")}
        className="col-start-1 row-start-1 row-span-2"
        onSelect={onSelect}
        onHover={onHover}
      />
      <SlotBox
        item={bySlot.helmet}
        label={ts("Helmet")}
        className="col-start-3 row-start-1"
        onSelect={onSelect}
        onHover={onHover}
      />
      <SlotBox
        item={bySlot[`offHand${suffix}`]}
        label={ts("Off Hand")}
        className="col-start-5 row-start-1 row-span-2"
        onSelect={onSelect}
        onHover={onHover}
      />
      <SlotBox
        item={bySlot.leftRing}
        label={ts("Ring")}
        className="col-start-2 row-start-2"
        onSelect={onSelect}
        onHover={onHover}
      />
      <SlotBox
        item={bySlot.body}
        label={ts("Body Armour")}
        className="col-start-3 row-start-2 row-span-2"
        onSelect={onSelect}
        onHover={onHover}
      />
      <div className="col-start-4 row-start-1 flex items-end">
        <SlotBox
          item={bySlot.amulet}
          label={ts("Amulet")}
          className="h-[50px] w-full"
          onSelect={onSelect}
          onHover={onHover}
        />
      </div>
      <SlotBox
        item={bySlot.rightRing}
        label={ts("Ring")}
        className="col-start-4 row-start-2"
        onSelect={onSelect}
        onHover={onHover}
      />
      <div className="col-start-1 col-span-2 row-start-3 flex justify-end">
        <SlotBox
          item={bySlot.gloves}
          label={ts("Gloves")}
          className="h-full w-[104px]"
          onSelect={onSelect}
          onHover={onHover}
        />
      </div>
      <div className="col-start-4 col-span-2 row-start-3 flex justify-start">
        <SlotBox
          item={bySlot.boots}
          label={ts("Boots")}
          className="h-full w-[104px]"
          onSelect={onSelect}
          onHover={onHover}
        />
      </div>
      <SlotBox
        item={bySlot.belt}
        label={ts("Belt")}
        className="col-start-3 row-start-4"
        onSelect={onSelect}
        onHover={onHover}
      />
    </div>
  );
}

function WeaponSetButton({
  set,
  label,
  isShown,
  isActive,
  onPickSet,
}: {
  set: number;
  label: string;
  isShown: boolean;
  isActive: boolean;
  onPickSet: (set: number) => void;
}) {
  const { t } = useI18n();
  const activeTone = "border-[#dfba78] bg-[#1e130b] text-[#f3dca4]";
  const idleTone = "border-[#33241a] hover:border-[#7a5828] hover:text-[#f3e9dc]";
  const suffix = isActive ? ` (${t("equip.active_set")})` : "";
  return (
    <button
      type="button"
      aria-pressed={isShown}
      onClick={() => onPickSet(set)}
      title={`${t("equip.show_set", { n: set })}${suffix}`}
      className={`min-w-7 rounded border px-2 py-0.5 font-semibold transition ${isShown ? activeTone : idleTone}`}
    >
      {label}
    </button>
  );
}

function WeaponSetSwitchRow({
  filledSets,
  shownSet,
  activeWeaponSet,
  onPickSet,
}: {
  filledSets: typeof WEAPON_SETS;
  shownSet: (typeof WEAPON_SETS)[number];
  activeWeaponSet?: number;
  onPickSet: (set: number) => void;
}) {
  const { t } = useI18n();
  if (!filledSets.some(({ set }) => set > 1)) return null;
  const visibleSets = WEAPON_SETS.filter((s) => s.set < 3 || filledSets.includes(s));
  return (
    <div className="mb-2 flex items-center gap-1.5 text-[11px] text-[#9c8985]" role="group" aria-label={t("equip.weapon_set")}>
      <span className="mr-0.5">{t("equip.weapon_set")}</span>
      {visibleSets.map(({ set, label }) => (
        <WeaponSetButton
          key={set}
          set={set}
          label={label}
          isShown={set === shownSet.set}
          isActive={set === activeWeaponSet}
          onPickSet={onPickSet}
        />
      ))}
    </div>
  );
}

function CharacterBoardSection({
  boardRef,
  bySlot,
  filledSets,
  shownSet,
  activeWeaponSet,
  onPickSet,
  onSelect,
  onHover,
}: {
  boardRef: RefObject<HTMLDivElement | null>;
  bySlot: Record<string, MobalyticsItem>;
  filledSets: typeof WEAPON_SETS;
  shownSet: (typeof WEAPON_SETS)[number];
  activeWeaponSet?: number;
  onPickSet: (set: number) => void;
  onSelect: (clicked: { item: MobalyticsItem; box: DOMRect }) => void;
  onHover: (item: MobalyticsItem | null, box?: DOMRect) => void;
}) {
  const { ts } = useI18n();
  return (
    <div className="w-full overflow-x-auto pb-0.5">
      <div
        ref={boardRef}
        className="relative mx-auto w-fit rounded-xl border border-[#2c1517] bg-[#0b080c]/90 px-4 py-3 shadow-[0_16px_50px_rgba(0,0,0,0.75)]"
      >
        <WeaponSetSwitchRow
          filledSets={filledSets}
          shownSet={shownSet}
          activeWeaponSet={activeWeaponSet}
          onPickSet={onPickSet}
        />
        <CharacterUpperGrid bySlot={bySlot} suffix={shownSet.suffix} onSelect={onSelect} onHover={onHover} />
        <div className="mt-2.5 flex items-end justify-center gap-2 border-t border-[#241316] pt-2.5">
          {FLASK_SLOTS.map(({ key, label, cls }) => (
            <SlotBox
              key={key}
              item={bySlot[key]}
              label={ts(label)}
              className={cls}
              onSelect={onSelect}
              onHover={onHover}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

function isAdvisedWeaponSetInactive(slot: string | undefined, activeWeaponSet?: number): boolean {
  if (!slot || !activeWeaponSet) return false;
  const set = weaponSetOfSlot(slot);
  return Boolean(set && set !== activeWeaponSet);
}

function AdvisedItemPopover({
  advised,
  boardRect,
  sessionId,
  guide,
  activeWeaponSet,
  onAskAdvised,
  onCloseAdvice,
}: {
  advised: { item: MobalyticsItem; box: DOMRect };
  boardRect?: DOMRect;
  sessionId: string | null;
  guide: BuildGuide | null;
  activeWeaponSet?: number;
  onAskAdvised: (item: MobalyticsItem) => void;
  onCloseAdvice: () => void;
}) {
  return (
    <ItemAdvicePopover
      key={advised.item.slot}
      item={advised.item}
      box={advised.box}
      board={boardRect}
      sessionId={sessionId}
      guide={guide?.slots[advised.item.slot]}
      swapGuide={guide?.slots[`${advised.item.slot}Swap`]}
      inactiveSet={isAdvisedWeaponSetInactive(advised.item.slot, activeWeaponSet)}
      onAsk={() => onAskAdvised(advised.item)}
      onClose={onCloseAdvice}
    />
  );
}

function HoverCardWhenIdle({
  advised,
  hovered,
  hoveredBox,
  hoverRating,
  boardRect,
}: {
  advised: { item: MobalyticsItem; box: DOMRect } | null;
  hovered: MobalyticsItem | null;
  hoveredBox: DOMRect | null;
  hoverRating: ItemRating | undefined;
  boardRect?: DOMRect;
}) {
  if (advised || !hovered || !hoveredBox) return null;
  return <ItemHoverCard item={hovered} rating={hoverRating} box={hoveredBox} board={boardRect} />;
}

function lookupCharacterHoverRating(
  isChar: boolean,
  hovered: MobalyticsItem | null,
  ratings: Record<string, ItemRating>
): ItemRating | undefined {
  if (!isChar || !hovered) return undefined;
  return ratings[hovered.slot];
}

export function PaperdollFloatingCards({
  view,
  advised,
  hovered,
  hoveredBox,
  ratings,
  boardRef,
  sessionId,
  guide,
  activeWeaponSet,
  onAskAdvised,
  onCloseAdvice,
}: {
  view: "character" | "squire";
  advised: { item: MobalyticsItem; box: DOMRect } | null;
  hovered: MobalyticsItem | null;
  hoveredBox: DOMRect | null;
  ratings: Record<string, ItemRating>;
  boardRef: RefObject<HTMLDivElement | null>;
  sessionId: string | null;
  guide: BuildGuide | null;
  activeWeaponSet?: number;
  onAskAdvised: (item: MobalyticsItem) => void;
  onCloseAdvice: () => void;
}) {
  const boardRect = boardRef.current?.getBoundingClientRect();
  const isChar = view === "character";
  const hoverRating = lookupCharacterHoverRating(isChar, hovered, ratings);
  return (
    <>
      <HoverCardWhenIdle
        advised={advised}
        hovered={hovered}
        hoveredBox={hoveredBox}
        hoverRating={hoverRating}
        boardRect={boardRect}
      />
      {isChar && advised && (
        <AdvisedItemPopover
          advised={advised}
          boardRect={boardRect}
          sessionId={sessionId}
          guide={guide}
          activeWeaponSet={activeWeaponSet}
          onAskAdvised={onAskAdvised}
          onCloseAdvice={onCloseAdvice}
        />
      )}
    </>
  );
}

function CharacterToolbarControls({
  sessionId,
  rating,
  guide,
  guideBusy,
  fileRef,
  onRateItems,
  onChangeGuide,
}: {
  sessionId: string | null;
  rating: boolean;
  guide: BuildGuide | null;
  guideBusy: boolean;
  fileRef: RefObject<HTMLInputElement | null>;
  onRateItems: () => void;
  onChangeGuide: (fn: (sid: string) => Promise<BuildGuide | null>) => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <span>{t("equip.hint")}</span>
      <button
        type="button"
        onClick={onRateItems}
        disabled={rating || !sessionId}
        className="inline-flex items-center gap-1 rounded border border-[#5c4527] bg-[#18110a] px-2 py-0.5 text-[11px] font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
        title={t("equip.rate_tip")}
      >
        {rating ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
        {t("equip.rate")}
      </button>
      <BuildGuideControls
        guide={guide}
        guideBusy={guideBusy}
        sessionId={sessionId}
        fileRef={fileRef}
        onChangeGuide={onChangeGuide}
      />
    </>
  );
}

export function PaperdollTopBar({
  view,
  sessionId,
  rating,
  guide,
  guideBusy,
  fileRef,
  squire,
  onSelectView,
  onRateItems,
  onChangeGuide,
  onResetSquire,
}: {
  view: "character" | "squire";
  sessionId: string | null;
  rating: boolean;
  guide: BuildGuide | null;
  guideBusy: boolean;
  fileRef: RefObject<HTMLInputElement | null>;
  squire: ReturnType<typeof useSquireController>;
  onSelectView: (next: "character" | "squire") => void;
  onRateItems: () => void;
  onChangeGuide: (fn: (sid: string) => Promise<BuildGuide | null>) => void;
  onResetSquire: () => void;
}) {
  return (
    <div className="mb-2 flex flex-wrap items-center justify-center gap-x-2.5 gap-y-1.5 text-[11px] text-[#9c8985]">
      {squire.squireAvailable && (
        <ViewModeSwitch view={view} squireCount={squire.squireItems.length} onSelectView={onSelectView} />
      )}
      {view === "character" ? (
        <CharacterToolbarControls
          sessionId={sessionId}
          rating={rating}
          guide={guide}
          guideBusy={guideBusy}
          fileRef={fileRef}
          onRateItems={onRateItems}
          onChangeGuide={onChangeGuide}
        />
      ) : (
        <SquireToolbarActions
          sessionId={sessionId}
          hasOverrides={squire.squireHasOverrides}
          busy={squire.squireBusy}
          onOpenPaste={() => squire.openPaste("")}
          onReset={onResetSquire}
        />
      )}
    </div>
  );
}

export function PaperdollStageContent({
  view,
  boardRef,
  bySlot,
  pickedSet,
  activeWeaponSet,
  squire,
  mutations,
  sessionId,
  variantIdx,
  locName,
  onPickSet,
  onSelectAdvised,
  onSelectElement,
  onHover,
}: {
  view: "character" | "squire";
  boardRef: RefObject<HTMLDivElement | null>;
  bySlot: Record<string, MobalyticsItem>;
  pickedSet: number | null;
  activeWeaponSet?: number;
  squire: ReturnType<typeof useSquireController>;
  mutations: ReturnType<typeof useSquireMutations>;
  sessionId: string | null;
  variantIdx: number;
  locName: (s: string) => string;
  onPickSet: (set: number) => void;
  onSelectAdvised: (clicked: { item: MobalyticsItem; box: DOMRect }) => void;
  onSelectElement: (el: AttachedBuildElement) => void;
  onHover: (item: MobalyticsItem | null, box?: DOMRect) => void;
}) {
  const { filledSets, shownSet } = resolveShownWeaponSet(bySlot, pickedSet, activeWeaponSet);
  const resetKey = `${sessionId ? sessionId : ""}:${variantIdx}`;
  return (
    <>
      {view === "squire" ? (
        <SquireBoardSection
          boardRef={boardRef}
          squire={squire}
          mutations={mutations}
          sessionId={sessionId}
          resetKey={resetKey}
          locName={locName}
          onSelectElement={onSelectElement}
          onHover={onHover}
        />
      ) : (
        <CharacterBoardSection
          boardRef={boardRef}
          bySlot={bySlot}
          filledSets={filledSets}
          shownSet={shownSet}
          activeWeaponSet={activeWeaponSet}
          onPickSet={onPickSet}
          onSelect={onSelectAdvised}
          onHover={onHover}
        />
      )}
      {squire.squirePasteSlot !== null && (
        <SquirePasteModal
          slot={squire.squirePasteSlot}
          rawText={squire.squireRawText}
          error={squire.squireError}
          busy={squire.squireBusy}
          onChangeText={(next) => {
            squire.setSquireRawText(next);
            squire.setSquireError(null);
          }}
          onClose={() => squire.setSquirePasteSlot(null)}
          onEquip={() => void mutations.handleEquipSquire()}
        />
      )}
    </>
  );
}
