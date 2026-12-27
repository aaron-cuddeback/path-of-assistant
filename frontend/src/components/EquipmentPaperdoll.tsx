"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { type AttachedBuildElement, type MobalyticsItem } from "@/lib/api";
import { toItemElement, useBuildGuide } from "./MobalyticsPanel";
import {
  PaperdollFloatingCards,
  PaperdollStageContent,
  PaperdollTopBar,
} from "./_EquipmentPaperdollBoard";
import {
  LocNameContext,
  RatingsContext,
  SelectedContext,
  useEquippedRatings,
  useGuideChanger,
  usePaperdollItemNames,
  useSquireController,
  useSquireMutations,
} from "./_EquipmentPaperdollParts";

interface EquipmentPaperdollProps {
  items: MobalyticsItem[];
  /** Weapons of weapon sets 2 and 3 */
  swapItems?: MobalyticsItem[];
  /** The weapon set PoB2 calculates with; missing in builds imported before it was read */
  activeWeaponSet?: number;
  sessionId: string | null;
  variantIdx: number;
  onSelectElement: (el: AttachedBuildElement) => void;
}

function resolveSelectedSlot(
  view: "character" | "squire",
  selectedSquire: MobalyticsItem | null,
  advised: { item: MobalyticsItem; box: DOMRect } | null
): string | null {
  if (view === "squire") return selectedSquire?.slot ?? null;
  return advised?.item.slot ?? null;
}

function resolvePaperdollBannerError(
  view: "character" | "squire",
  ratingError: string | null,
  squirePasteSlot: string | null,
  squireError: string | null
): string | null {
  if (view === "character") return ratingError;
  return squirePasteSlot === null ? squireError : null;
}

export default function EquipmentPaperdoll({
  items,
  swapItems,
  activeWeaponSet,
  sessionId,
  variantIdx,
  onSelectElement,
}: EquipmentPaperdollProps) {
  const [hovered, setHoveredItem] = useState<MobalyticsItem | null>(null);
  const [hoveredBox, setHoveredBox] = useState<DOMRect | null>(null);
  const [advised, setAdvised] = useState<{ item: MobalyticsItem; box: DOMRect } | null>(null);
  const [pickedSet, setPickedSet] = useState<number | null>(null);
  const [view, setView] = useState<"character" | "squire">("character");
  const boardRef = useRef<HTMLDivElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  const { ratings, rating, ratingError, setRatingError, rateItems } = useEquippedRatings(items, sessionId);
  const [guide, setGuide] = useBuildGuide(sessionId, variantIdx, true, items);
  const { guideBusy, changeGuide } = useGuideChanger(sessionId, variantIdx, setGuide, setRatingError);
  const forceCharView = useCallback(() => setView("character"), []);
  const squire = useSquireController(sessionId, items, variantIdx, forceCharView);
  const mutations = useSquireMutations(sessionId, squire);
  const { bySlot, locName } = usePaperdollItemNames(items, swapItems, squire.squireItems);

  useEffect(() => {
    setAdvised(null);
    setPickedSet(null);
  }, [items, sessionId, variantIdx]);

  const setHovered = useCallback((item: MobalyticsItem | null, box?: DOMRect) => {
    setHoveredItem(item);
    setHoveredBox(box ?? null);
  }, []);

  const selectedSlot = resolveSelectedSlot(view, squire.selectedSquire, advised);
  const activeBannerError = resolvePaperdollBannerError(view, ratingError, squire.squirePasteSlot, squire.squireError);

  return (
    <RatingsContext.Provider value={ratings}>
      <SelectedContext.Provider value={selectedSlot}>
        <LocNameContext.Provider value={locName}>
          <div className="flex flex-col items-center py-1.5 [overflow-anchor:none]">
            <PaperdollTopBar
              view={view}
              sessionId={sessionId}
              rating={rating}
              guide={guide}
              guideBusy={guideBusy}
              fileRef={fileRef}
              squire={squire}
              onSelectView={(next) => {
                setView(next);
                if (next === "character") squire.setSelectedSquire(null);
                else setAdvised(null);
              }}
              onRateItems={rateItems}
              onChangeGuide={(fn) => void changeGuide(fn)}
              onResetSquire={() => void mutations.handleResetSquire()}
            />
            {activeBannerError && (
              <div className="mb-2 max-w-xl rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 py-1 text-xs text-[#f2a7a7]">
                {activeBannerError}
              </div>
            )}
            <PaperdollStageContent
              view={view}
              boardRef={boardRef}
              bySlot={bySlot}
              pickedSet={pickedSet}
              activeWeaponSet={activeWeaponSet}
              squire={squire}
              mutations={mutations}
              sessionId={sessionId}
              variantIdx={variantIdx}
              locName={locName}
              onPickSet={(set) => {
                setPickedSet(set);
                setAdvised(null);
              }}
              onSelectAdvised={setAdvised}
              onSelectElement={onSelectElement}
              onHover={setHovered}
            />
            <PaperdollFloatingCards
              view={view}
              advised={advised}
              hovered={hovered}
              hoveredBox={hoveredBox}
              ratings={ratings}
              boardRef={boardRef}
              sessionId={sessionId}
              guide={guide}
              activeWeaponSet={activeWeaponSet}
              onAskAdvised={(item) => {
                onSelectElement(toItemElement(item));
                setAdvised(null);
              }}
              onCloseAdvice={() => setAdvised(null)}
            />
          </div>
        </LocNameContext.Provider>
      </SelectedContext.Provider>
    </RatingsContext.Provider>
  );
}
