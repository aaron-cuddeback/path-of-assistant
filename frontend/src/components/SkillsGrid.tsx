"use client";

import { type RefObject, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { BookOpen, GripVertical } from "lucide-react";
import {
  type AttachedBuildElement,
  type GemDetail,
  type GuideSkill,
  type MobalyticsSkill,
  getGemDetails,
} from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { HAVE } from "./ItemAdvicePopover";
import { DRAG_MIME, toSkillElement, useBuildGuide } from "./MobalyticsPanel";

interface SkillsGridProps {
  sessionId: string | null;
  variantIdx: number;
  skills: MobalyticsSkill[];
  gemRequirements?: { str?: number; dex?: number; int?: number };
  onSelectElement: (el: AttachedBuildElement) => void;
}

/** "Lv 7 · 12%" for a gem imported with its level; empty for level 1 without quality or no data. */
function gemLevelLabel(gem: { level?: number | null; quality?: number | null }): string {
  const parts: string[] = [];
  if (typeof gem.level === "number" && gem.level > 1) parts.push(`Lv ${gem.level}`);
  if (typeof gem.quality === "number" && gem.quality > 0) parts.push(`${gem.quality}%`);
  return parts.join(" · ");
}

function useGemTooltipPosition(
  box: DOMRect,
  detail: GemDetail | undefined,
  ref: RefObject<HTMLDivElement | null>
) {
  const [pos, setPos] = useState({ left: box.right + 10, top: box.top });
  useLayoutEffect(() => {
    const width = 320;
    const margin = 10;
    const height = ref.current?.offsetHeight ?? 180;
    const fitsRight = box.right + 10 + width <= window.innerWidth - margin;
    const left = fitsRight ? box.right + 10 : Math.max(margin, box.left - width - 10);
    const top = Math.max(margin, Math.min(box.top, window.innerHeight - height - margin));
    setPos({ left, top });
  }, [box, detail, ref]);
  return pos;
}

function GemHoverDetails({ detail }: { detail: GemDetail }) {
  return (
    <>
      {detail.tags && <div className="text-[10px] text-[#b49d8a]">{detail.tags}</div>}
      {detail.description && <p className="text-[#dfd8cf]">{detail.description}</p>}
      {detail.effects.length > 0 && (
        <ul className="space-y-0.5 border-t border-[#2c1d16] pt-1.5 text-[11px] text-[#9ec4e6]">
          {detail.effects.map((eff, i) => (
            <li key={i}>• {eff}</li>
          ))}
        </ul>
      )}
    </>
  );
}

function GemHoverCard({
  detail,
  fallbackName,
  localizedFallback,
  box,
}: {
  detail?: GemDetail;
  fallbackName: string;
  localizedFallback: string;
  box: DOMRect;
}) {
  const { t } = useI18n();
  const ref = useRef<HTMLDivElement | null>(null);
  const pos = useGemTooltipPosition(box, detail, ref);
  const primaryName = detail?.localized_name || localizedFallback || fallbackName;
  const showEnglishSub = primaryName.toLowerCase() !== fallbackName.toLowerCase();

  return (
    <div
      ref={ref}
      role="tooltip"
      style={{ left: pos.left, top: pos.top, width: 320 }}
      className="pointer-events-none fixed z-[60] space-y-2 rounded-lg border border-[#7a5828] bg-[#0c0809]/95 p-3 text-[11.5px] leading-relaxed shadow-[0_18px_48px_rgba(0,0,0,0.88)] backdrop-blur-sm"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="font-display text-xs font-semibold text-[#f3dca4]">{primaryName}</div>
          {showEnglishSub && <div className="text-[10px] text-[#9c8985]">({fallbackName})</div>}
        </div>
        {detail && (
          <span className="shrink-0 rounded bg-[#1e130b] px-1.5 py-0.5 text-[9px] uppercase text-[#e2b66d]">
            {t(detail.support ? "skills.support" : "skills.skill")}
          </span>
        )}
      </div>
      {detail && <GemHoverDetails detail={detail} />}
    </div>
  );
}

function GuideSkillEntry({
  skill,
  locName,
}: {
  skill: GuideSkill;
  locName: (n: string) => string;
}) {
  const { t } = useI18n();
  const lSkill = locName(skill.name);
  return (
    <div>
      <div
        className="flex items-center gap-2 font-semibold text-[#f3e8dc]"
        title={t(HAVE[skill.have].label)}
      >
        {HAVE[skill.have].icon}
        <span>
          {lSkill}
          {lSkill !== skill.name && (
            <span className="ml-1 font-normal text-[#9c8985]">({skill.name})</span>
          )}
        </span>
        {skill.from_level !== null && (
          <span className="font-normal text-[#f0a35c]">Lv {skill.from_level}+</span>
        )}
      </div>
      {skill.supports.map((support, j) => {
        const lSup = locName(support.name);
        const tipKey = support.have === "partly" ? "have.other_tier" : HAVE[support.have].label;
        return (
          <div
            key={j}
            className="ml-5 mt-0.5 flex items-center gap-2 text-[#cfc3bc]"
            title={t(tipKey)}
          >
            {HAVE[support.have].icon}
            <span>
              {lSup}
              {lSup !== support.name && (
                <span className="ml-1 text-[10px] text-[#8a7672]">({support.name})</span>
              )}
            </span>
          </div>
        );
      })}
    </div>
  );
}

/** The guide's skills, closed until the player opens it. */
function GuideSkills({
  skills,
  locName,
}: {
  skills: GuideSkill[];
  locName: (n: string) => string;
}) {
  const { t } = useI18n();
  const now = skills.filter((s) => s.from_level === null);
  const used = now.filter((s) => s.have === "yes").length;
  return (
    <details className="rounded-lg border border-[#2c1517] bg-[#0e0809]/90 text-xs">
      <summary className="flex cursor-pointer items-center gap-2 px-4 py-2.5 text-[#dfba78]">
        <BookOpen className="h-3.5 w-3.5" />
        {t("skills.guide_title")}
        <span className="text-[#9c8985]">
          {used} / {now.length}
        </span>
      </summary>
      <div className="grid gap-x-6 gap-y-3 border-t border-[#261315] px-4 py-3 sm:grid-cols-2 lg:grid-cols-3">
        {skills.map((skill, i) => (
          <GuideSkillEntry key={i} skill={skill} locName={locName} />
        ))}
      </div>
    </details>
  );
}

async function fetchGemDetailsOrEmpty(
  names: string[],
  lang: string
): Promise<Record<string, GemDetail>> {
  try {
    return await getGemDetails(names, lang);
  } catch {
    return {};
  }
}

function useGemDetailsMap(skillNames: string[], lang: string): Record<string, GemDetail> {
  const [gemDetails, setGemDetails] = useState<Record<string, GemDetail>>({});
  const namesRef = useRef(skillNames);
  namesRef.current = skillNames;
  const skillNamesKey = skillNames.join("\u0001");

  useEffect(() => {
    if (!skillNamesKey) return;
    let cancelled = false;
    void fetchGemDetailsOrEmpty(namesRef.current, lang).then((details) => {
      if (!cancelled) setGemDetails(details);
    });
    return () => {
      cancelled = true;
    };
  }, [skillNamesKey, lang]);

  return gemDetails;
}

function GemRequirementsBar({
  gemRequirements,
}: {
  gemRequirements?: { str?: number; dex?: number; int?: number };
}) {
  const { t, ts } = useI18n();
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[#2c1517] bg-[#0e0809]/90 px-4 py-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-4">
        {gemRequirements && (
          <div className="flex items-center gap-2">
            <span className="text-[#9c8985]">{t("skills.requirements")}</span>
            <span className="font-semibold text-[#e05b5b]">
              {ts("Strength")} {gemRequirements.str ?? 0}
            </span>
            <span className="text-[#5a2c30]">•</span>
            <span className="font-semibold text-[#69c97a]">
              {ts("Dexterity")} {gemRequirements.dex ?? 0}
            </span>
            <span className="text-[#5a2c30]">•</span>
            <span className="font-semibold text-[#7b9cf5]">
              {ts("Intelligence")} {gemRequirements.int ?? 0}
            </span>
          </div>
        )}
      </div>
      <span className="text-[11px] text-[#8c7470]">{t("skills.drag_hint")}</span>
    </div>
  );
}

function SupportGemRow({
  sub,
  localizedName,
  onHover,
}: {
  sub: MobalyticsSkill["supports"][number];
  localizedName: string;
  onHover: (hovered: { name: string; box: DOMRect } | null) => void;
}) {
  const showSubEn = localizedName.toLowerCase() !== sub.name.toLowerCase();
  const lvl = gemLevelLabel(sub);
  return (
    <div
      onMouseEnter={(e) => onHover({ name: sub.name, box: e.currentTarget.getBoundingClientRect() })}
      onMouseLeave={() => onHover(null)}
      className="flex items-center gap-2.5 rounded px-1 py-0.5 text-xs text-[#dfd8cf] transition hover:bg-[#1c1012]"
    >
      {sub.icon_url ? (
        <img
          src={sub.icon_url}
          alt={sub.name}
          className="h-6 w-6 shrink-0 rounded-full border border-[#3a1c1e] bg-[#070506] object-contain"
        />
      ) : (
        <span className="h-5 w-5 shrink-0 rounded-full border border-[#3a1c1e] bg-[#190d10]" />
      )}
      <div className="min-w-0 flex-1">
        <div className="truncate">{localizedName}</div>
        {showSubEn && <div className="truncate text-[10px] text-[#8a7672]">({sub.name})</div>}
      </div>
      {lvl && <span className="ml-auto shrink-0 text-[10px] text-[#9c8985]">{lvl}</span>}
    </div>
  );
}

function SkillGemCard({
  skill,
  idx,
  gemDetails,
  locName,
  onSelectElement,
  onHover,
}: {
  skill: MobalyticsSkill;
  idx: number;
  gemDetails: Record<string, GemDetail>;
  locName: (n: string) => string;
  onSelectElement: (el: AttachedBuildElement) => void;
  onHover: (hovered: { name: string; box: DOMRect } | null) => void;
}) {
  const { t } = useI18n();
  const el = toSkillElement(skill);
  const lSkill = gemDetails[skill.name]?.localized_name || locName(skill.name);
  const showSkillEn = lSkill.toLowerCase() !== skill.name.toLowerCase();
  const lvl = gemLevelLabel(skill);

  const handleDragStart = (e: React.DragEvent) => {
    e.dataTransfer.setData(DRAG_MIME, JSON.stringify(el));
    e.dataTransfer.effectAllowed = "copy";
    onHover(null);
  };

  return (
    <div
      draggable
      onDragStart={handleDragStart}
      onClick={() => onSelectElement(el)}
      className="group cursor-grab rounded-lg border border-[#33181a] bg-[#110a0c]/95 transition hover:border-[#8f2929] active:cursor-grabbing"
    >
      <div
        onMouseEnter={(e) => onHover({ name: skill.name, box: e.currentTarget.getBoundingClientRect() })}
        onMouseLeave={() => onHover(null)}
        className="flex items-center gap-3 border-b border-[#261315] px-3.5 py-3"
      >
        <div className="relative h-10 w-10 shrink-0">
          {skill.icon_url && (
            <img
              src={skill.icon_url}
              alt={skill.name}
              className="h-10 w-10 rounded border border-[#4a2023] bg-[#070506] object-contain"
            />
          )}
          <span className="absolute -bottom-1 -right-1 flex h-4 w-4 items-center justify-center rounded bg-[#1d0f12] text-[10px] font-bold text-[#e2b66d] ring-1 ring-[#4a2023]">
            {idx + 1}
          </span>
        </div>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold text-[#f3e8dc]">
            {lSkill}
            {lvl && <span className="ml-1.5 text-[11px] font-normal text-[#e2b66d]">{lvl}</span>}
          </div>
          {showSkillEn && <div className="truncate text-[10px] text-[#8a7672]">({skill.name})</div>}
          <div className="text-[11px] text-[#9c8985]">
            {t("skills.supports", { n: skill.supports.length })}
          </div>
        </div>
        <GripVertical className="h-4 w-4 text-[#6e5557] opacity-40 group-hover:opacity-100" />
      </div>

      <div className="space-y-2 p-3">
        {skill.supports.length === 0 ? (
          <div className="py-1 text-xs text-[#6e5a57]">{t("skills.no_supports")}</div>
        ) : (
          skill.supports.map((sub) => (
            <SupportGemRow
              key={sub.name}
              sub={sub}
              localizedName={gemDetails[sub.name]?.localized_name || locName(sub.name)}
              onHover={onHover}
            />
          ))
        )}
      </div>
    </div>
  );
}

export default function SkillsGrid({
  sessionId,
  variantIdx,
  skills,
  gemRequirements,
  onSelectElement,
}: SkillsGridProps) {
  const { lang } = useI18n();
  const [guide] = useBuildGuide(sessionId, variantIdx, true, skills);
  const guideSkills = useMemo(() => guide?.skills ?? [], [guide]);
  const [hoveredGem, setHoveredGem] = useState<{ name: string; box: DOMRect } | null>(null);

  const skillNames = useMemo(
    () => [
      ...skills.flatMap((s) => [s.name, ...s.supports.map((sup) => sup.name)]),
      ...guideSkills.flatMap((s) => [s.name, ...s.supports.map((sup) => sup.name)]),
    ],
    [skills, guideSkills]
  );
  const { locName } = useLocalizedGameTexts(skillNames, []);
  const gemDetails = useGemDetailsMap(skillNames, lang);

  return (
    <div className="space-y-4 py-3">
      <GemRequirementsBar gemRequirements={gemRequirements} />
      {guideSkills.length > 0 && <GuideSkills skills={guideSkills} locName={locName} />}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {skills.map((skill, idx) => (
          <SkillGemCard
            key={`${skill.name}-${idx}`}
            skill={skill}
            idx={idx}
            gemDetails={gemDetails}
            locName={locName}
            onSelectElement={onSelectElement}
            onHover={setHoveredGem}
          />
        ))}
      </div>

      {hoveredGem && gemDetails[hoveredGem.name] && (
        <GemHoverCard
          detail={gemDetails[hoveredGem.name]}
          fallbackName={hoveredGem.name}
          localizedFallback={locName(hoveredGem.name)}
          box={hoveredGem.box}
        />
      )}
    </div>
  );
}
