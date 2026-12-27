"use client";

import React, { useCallback, useState, type FormEvent, type ReactNode } from "react";
import {
  BookmarkCheck,
  ExternalLink,
  Heart,
  Layers,
  Link2,
  Loader2,
  Network,
  PanelLeft,
  RefreshCw,
  Settings,
  Shield,
  Sparkles,
  Swords,
  X,
} from "lucide-react";
import type {
  AttachedBuildElement,
  MobalyticsBuild,
  MobalyticsVariant,
  OverlayLocalChange,
  PassivePlan,
  PoBCalculatedStats,
  TreeLayoutData,
} from "@/lib/api";
import type { useI18n } from "@/lib/i18n";
import type { PassiveNodeHighlight } from "@/lib/passiveTreeLookup";
import { resourceWarnings } from "@/lib/resourceWarnings";
import { SUPPORT_URL } from "@/lib/settings";
import type { PassiveRespecState } from "@/lib/usePassiveRespec";
import EquipmentPaperdoll from "./EquipmentPaperdoll";
import PassiveRespecPanel, { PassivePlanDetails } from "./PassiveRespecPanel";
import PassiveTreeCanvas from "./PassiveTreeCanvas";
import SkillsGrid from "./SkillsGrid";
import type { TranslateFn, WorkspaceTab } from "./_ChatInterfaceHelpers";

type ServerTextFn = ReturnType<typeof useI18n>["ts"];
type UpdateBadgeState = "update" | "restart" | null;
type ResistanceStats = Exclude<PoBCalculatedStats["resistances"], undefined>;
type OffenceStats = Exclude<PoBCalculatedStats["offence"], undefined>;
type DefenceStats = Exclude<PoBCalculatedStats["defence"], undefined>;

interface ResistanceRow {
  lbl: string;
  full: string;
  val: number;
  oc: number | null | undefined;
  cls: string;
}

type RawResistanceRow = [
  string,
  string,
  number | null | undefined,
  number | null | undefined,
  string,
];

interface LocalChangesToggleState {
  showLocalChanges: boolean;
  onToggleLocalChanges: () => void;
}

export interface ChatInterfaceWorkspaceProps {
  mobaUrl: string;
  mobaLoading: boolean;
  mobaError: string | null;
  overlayLaunching: boolean;
  overlayStatus: string | null;
  memSummary: string;
  updateBadge: UpdateBadgeState;
  workspaceTab: WorkspaceTab;
  activeSessionId: string | null;
  activeVariant: MobalyticsVariant | null;
  activeVariantIdx: number;
  loadedBuild: MobalyticsBuild | null;
  undoingLocal: boolean;
  zoneChip: ReactNode;
  passiveRespec: PassiveRespecState;
  planIsStale: boolean;
  treeKey: string;
  treeClass: string;
  treeAscendancy: string;
  selectedPassiveIds: string[];
  treeLayout: TreeLayoutData | null;
  activePassiveHighlight: PassiveNodeHighlight | null;
  passivePlan: PassivePlan | null;
  onToggleSidebar: () => void;
  onMobaUrlChange: (url: string) => void;
  onLoadMobalytics: (e?: FormEvent) => void;
  onSyncLocalPoB: () => void;
  onLaunchOverlay: () => void;
  onOpenMemory: () => void;
  onOpenSettings: () => void;
  onHideBuildStage: () => void;
  onSelectTab: (tab: WorkspaceTab) => void;
  onSelectVariant: (idx: number) => void;
  onSelectElement: (el: AttachedBuildElement) => void;
  onClearPassiveHighlight: () => void;
  onUndoLocalChanges: () => void;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}

function settingsButtonTitle(updateBadge: UpdateBadgeState, t: TranslateFn): string {
  if (updateBadge === "update") return t("nav.update_available_tip");
  if (updateBadge === "restart") return t("nav.update_restart_tip");
  return t("nav.settings_tip");
}

function countSwapItems(variant: MobalyticsVariant): number {
  return variant.swap_items ? variant.swap_items.length : 0;
}

function equipmentCountLabel(activeVariant: MobalyticsVariant | null): string {
  if (!activeVariant) return "";
  return `(${activeVariant.items.length + countSwapItems(activeVariant)})`;
}

function skillsCountLabel(activeVariant: MobalyticsVariant | null): string {
  if (!activeVariant) return "";
  return `(${activeVariant.skills.length})`;
}

function tabButtonClass(active: boolean): string {
  const tone = active
    ? "border border-[#7a5828] bg-[#1e130b] text-[#f3dca4]"
    : "text-[#9c8985] hover:text-[#f3e9dc]";
  return `inline-flex shrink-0 items-center gap-1.5 rounded px-2.5 py-1 text-xs font-medium transition ${tone}`;
}

function hasPobStats(stats: PoBCalculatedStats | undefined): stats is PoBCalculatedStats {
  if (!stats) return false;
  return [stats.offence, stats.defence, stats.resistances].some(Boolean);
}

function isDefinedResistance(
  row: RawResistanceRow
): row is [string, string, number, number | null | undefined, string] {
  return row[2] != null;
}

function buildResistanceRows(res: ResistanceStats): ResistanceRow[] {
  const raw: RawResistanceRow[] = [
    ["F", "Fire res", res.fire, res.fire_overcap, "text-[#f28c6b]"],
    ["C", "Cold res", res.cold, res.cold_overcap, "text-[#7cc7f7]"],
    ["L", "Lightning res", res.lightning, res.lightning_overcap, "text-[#f5db73]"],
    ["Ch", "Chaos res", res.chaos, res.chaos_overcap, "text-[#d28cf5]"],
  ];
  return raw
    .filter(isDefinedResistance)
    .map(([lbl, full, val, oc, cls]) => ({ lbl, full, val, oc, cls }));
}

function positiveValue(value: number | null | undefined): number | null {
  if (value == null) return null;
  return value > 0 ? value : null;
}

function formatLocalChangeLine(
  c: OverlayLocalChange,
  locName: (name: string) => string,
  t: TranslateFn,
  ts: ServerTextFn
): string {
  const replaced = c.replaced ? ` (${t("local.was", { name: locName(c.replaced) })})` : "";
  return `${ts(c.slot_label)}: ${locName(c.item)}${replaced}`;
}

function buildLocalChangesTooltip(
  changes: OverlayLocalChange[],
  locName: (name: string) => string,
  t: TranslateFn,
  ts: ServerTextFn
): string {
  const lines = changes.map((c) => formatLocalChangeLine(c, locName, t, ts));
  return [
    `${t("local.unsaved")}:`,
    ...lines,
    t("local.undo_note", { sync: t("nav.sync_pob") }),
  ].join("\n");
}

function autoSkillTooltip(
  autoSkill: { skill: string; selected: string },
  locName: (name: string) => string,
  t: TranslateFn
): string {
  return t("stats.main_skill_auto", {
    skill: locName(autoSkill.skill),
    selected: locName(autoSkill.selected),
  });
}

function mainSkillTooltip(
  loadedBuild: MobalyticsBuild,
  locName: (name: string) => string,
  t: TranslateFn
): string {
  if (loadedBuild.auto_main_skill) {
    return autoSkillTooltip(loadedBuild.auto_main_skill, locName, t);
  }
  const skill = loadedBuild.main_skill ? loadedBuild.main_skill : "";
  return t("stats.main_skill", { skill: locName(skill) });
}

function resistanceTitle(row: ResistanceRow, t: TranslateFn, ts: ServerTextFn): string {
  if (row.oc != null && row.oc > 0) {
    return `${ts(row.full)}\n${t("stats.overcap", { n: row.oc })}`;
  }
  return ts(row.full);
}

function resistanceValueClass(row: ResistanceRow): string {
  const uncapped = row.lbl !== "Ch" && row.val < 75;
  return uncapped ? "font-semibold text-[#ff6b6b]" : "font-medium text-[#e6dfd7]";
}

interface WorkspaceHeaderProps {
  mobaUrl: string;
  mobaLoading: boolean;
  mobaError: string | null;
  overlayLaunching: boolean;
  overlayStatus: string | null;
  memSummary: string;
  updateBadge: UpdateBadgeState;
  onToggleSidebar: () => void;
  onMobaUrlChange: (url: string) => void;
  onLoadMobalytics: (e?: FormEvent) => void;
  onSyncLocalPoB: () => void;
  onLaunchOverlay: () => void;
  onOpenMemory: () => void;
  onOpenSettings: () => void;
  onHideBuildStage: () => void;
  t: TranslateFn;
}

function HeaderBrand({
  onToggleSidebar,
  t,
}: Pick<WorkspaceHeaderProps, "onToggleSidebar" | "t">) {
  return (
    <>
      <button
        onClick={onToggleSidebar}
        className="shrink-0 rounded border border-[#3a1e20] bg-[#130a0b] p-1.5 text-[#d1c5be] transition hover:border-[#7a2a2e]"
        title={t("nav.toggle_sidebar")}
      >
        <PanelLeft className="h-4 w-4" />
      </button>

      <div className="flex shrink-0 items-center gap-2">
        <img
          src="/logo.png"
          alt="Path of Assistant"
          className="h-7 w-7 shrink-0 rounded-sm border border-[#7a5828]/80 object-cover"
        />
        <span className="hidden whitespace-nowrap font-display text-sm font-semibold tracking-wide text-[#f3e9dc] [@container(min-width:1100px)]:inline">
          Path of Assistant
        </span>
      </div>
    </>
  );
}

function ImportBuildForm({
  mobaUrl,
  mobaLoading,
  onMobaUrlChange,
  onLoadMobalytics,
  t,
}: Pick<
  WorkspaceHeaderProps,
  "mobaUrl" | "mobaLoading" | "onMobaUrlChange" | "onLoadMobalytics" | "t"
>) {
  return (
    <form
      onSubmit={onLoadMobalytics}
      className="flex flex-1 items-center gap-1.5 [@container(max-width:559px)]:order-last [@container(max-width:559px)]:basis-full"
    >
      <div className="relative min-w-[100px] flex-1">
        <Link2 className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[#806866]" />
        <input
          value={mobaUrl}
          onChange={(e) => onMobaUrlChange(e.target.value)}
          placeholder={t("nav.import_placeholder")}
          className="w-full rounded border border-[#3a1e20] bg-[#0e0809] py-1.5 pl-8 pr-3 text-xs text-[#f3e9dc] placeholder:text-[#6e5a57] focus:border-[#9a2c2c] focus:outline-none"
        />
      </div>
      <button
        type="submit"
        disabled={mobaLoading || !mobaUrl.trim()}
        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-3 py-1.5 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-40"
      >
        {mobaLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : t("nav.import_build")}
      </button>
    </form>
  );
}

function OverlayHeaderButton({
  overlayLaunching,
  overlayStatus,
  onLaunchOverlay,
  t,
}: Pick<
  WorkspaceHeaderProps,
  "overlayLaunching" | "overlayStatus" | "onLaunchOverlay" | "t"
>) {
  const icon = overlayLaunching ? (
    <Loader2 className="h-3.5 w-3.5 animate-spin text-[#dfba78]" />
  ) : (
    <Layers className="h-3.5 w-3.5 text-[#dfba78]" />
  );
  return (
    <button
      onClick={onLaunchOverlay}
      disabled={overlayLaunching}
      className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border border-[#6e3a2b] bg-[#1f1011] px-2.5 py-1.5 text-xs font-medium text-[#f6d99a] transition hover:border-[#dfba78] hover:bg-[#291416] disabled:opacity-50"
      title={t("nav.overlay_tip")}
    >
      {icon}
      <span className="hidden [@container(min-width:800px)]:inline">
        {overlayStatus || t("nav.overlay")}
      </span>
    </button>
  );
}

function SettingsHeaderButton({
  updateBadge,
  onOpenSettings,
  t,
}: Pick<WorkspaceHeaderProps, "updateBadge" | "onOpenSettings" | "t">) {
  return (
    <button
      onClick={onOpenSettings}
      className="relative inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border border-[#3a1e20] bg-[#130a0b] px-2.5 py-1.5 text-xs text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#f3e9dc]"
      title={settingsButtonTitle(updateBadge, t)}
      aria-label={t("nav.settings")}
    >
      <Settings className="h-3.5 w-3.5" />
      {updateBadge && (
        <span className="h-2 w-2 rounded-full bg-[#e8c682] shadow-[0_0_8px_#e8c682]" />
      )}
    </button>
  );
}

function SyncPoBButton({
  mobaLoading,
  onSyncLocalPoB,
  t,
}: Pick<WorkspaceHeaderProps, "mobaLoading" | "onSyncLocalPoB" | "t">) {
  const spinClass = mobaLoading ? "animate-spin" : "";
  return (
    <button
      onClick={onSyncLocalPoB}
      disabled={mobaLoading}
      className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border border-[#4a2225] bg-[#190e10] px-2.5 py-1.5 text-xs font-medium text-[#f3dca4] transition hover:border-[#dfba78] disabled:opacity-50"
      title={t("nav.sync_tip")}
    >
      <RefreshCw className={`h-3.5 w-3.5 text-[#dfba78] ${spinClass}`} />
      <span className="hidden [@container(min-width:800px)]:inline">{t("nav.sync_pob")}</span>
    </button>
  );
}

function HeaderActions(props: WorkspaceHeaderProps) {
  const { memSummary, onOpenMemory, onHideBuildStage, t } = props;
  const memoryTitle = memSummary ? t("memory.tip", { text: memSummary }) : t("nav.build_memory");

  return (
    <>
      <SyncPoBButton
        mobaLoading={props.mobaLoading}
        onSyncLocalPoB={props.onSyncLocalPoB}
        t={t}
      />
      <OverlayHeaderButton
        overlayLaunching={props.overlayLaunching}
        overlayStatus={props.overlayStatus}
        onLaunchOverlay={props.onLaunchOverlay}
        t={t}
      />
      <button
        onClick={onOpenMemory}
        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border border-[#5c4527]/70 bg-[#18110a] px-2.5 py-1.5 text-xs font-medium text-[#dfba78] transition hover:border-[#c89b54]"
        title={memoryTitle}
        aria-label={t("nav.build_memory")}
      >
        <BookmarkCheck className="h-3.5 w-3.5" />
        <span className="hidden [@container(min-width:960px)]:inline">{t("nav.build_memory")}</span>
      </button>
      <SettingsHeaderButton
        updateBadge={props.updateBadge}
        onOpenSettings={props.onOpenSettings}
        t={t}
      />
      <button
        onClick={onHideBuildStage}
        className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded border border-[#3a1e20] bg-[#130a0b] px-2.5 py-1.5 text-xs text-[#d1c5be] transition hover:border-[#9a2c2c] hover:text-[#f3e9dc]"
        title={t("nav.hide_tip")}
      >
        <X className="h-3.5 w-3.5" />
        <span className="hidden [@container(min-width:960px)]:inline">{t("nav.hide")}</span>
      </button>
    </>
  );
}

function WorkspaceHeader(props: WorkspaceHeaderProps) {
  return (
    <header className="[container-type:inline-size] shrink-0 border-b border-[#2a1618] bg-[#090607]/90 px-3 py-2 backdrop-blur-md">
      <div className="flex flex-nowrap items-center gap-1.5 [@container(max-width:559px)]:flex-wrap">
        <HeaderBrand onToggleSidebar={props.onToggleSidebar} t={props.t} />
        <ImportBuildForm
          mobaUrl={props.mobaUrl}
          mobaLoading={props.mobaLoading}
          onMobaUrlChange={props.onMobaUrlChange}
          onLoadMobalytics={props.onLoadMobalytics}
          t={props.t}
        />
        <HeaderActions {...props} />
      </div>
      {props.mobaError && (
        <div className="mt-2 rounded border border-[#8f2929]/60 bg-[#240d0f] px-3 py-1.5 text-xs text-[#f2a7a7]">
          {props.mobaError}
        </div>
      )}
    </header>
  );
}

interface VariantSwitcherProps {
  loadedBuild: MobalyticsBuild;
  activeVariantIdx: number;
  onSelectVariant: (idx: number) => void;
}

function variantButtonTone(active: boolean): string {
  return active
    ? "border-[#e2b66d] bg-[#24170c] font-semibold text-[#f3dca4]"
    : "border-[#2c1517] bg-[#11090a] text-[#9c8284] hover:text-[#dfd8cf]";
}

function VariantButtons({
  loadedBuild,
  activeVariantIdx,
  onSelectVariant,
}: VariantSwitcherProps) {
  if (loadedBuild.variants.length <= 1) return null;
  return (
    <div className="flex shrink-0 items-center gap-1">
      {loadedBuild.variants.map((v, idx) => (
        <button
          key={v.id}
          onClick={() => onSelectVariant(idx)}
          className={`shrink-0 whitespace-nowrap rounded border px-2 py-1 text-[11px] transition ${variantButtonTone(idx === activeVariantIdx)}`}
        >
          {v.title}
        </button>
      ))}
    </div>
  );
}

function BuildExternalLink({ loadedBuild }: { loadedBuild: MobalyticsBuild }) {
  if (!loadedBuild.url.startsWith("http")) return null;
  return (
    <a
      href={loadedBuild.url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex shrink-0 items-center gap-1 rounded border border-[#3a1c1e] bg-[#140a0b] px-2 py-1 text-[11px] text-[#e2b66d] hover:border-[#8f2929]"
    >
      <span className="max-w-[140px] truncate">{loadedBuild.title}</span>
      <ExternalLink className="h-3 w-3 shrink-0" />
    </a>
  );
}

function VariantSwitcher(props: VariantSwitcherProps) {
  const showBar =
    props.loadedBuild.variants.length > 1 || props.loadedBuild.url.startsWith("http");
  if (!showBar) return null;

  return (
    <div className="flex shrink-0 flex-nowrap items-center gap-2">
      <VariantButtons {...props} />
      <BuildExternalLink loadedBuild={props.loadedBuild} />
    </div>
  );
}

interface WorkspaceTabsProps {
  workspaceTab: WorkspaceTab;
  onSelectTab: (tab: WorkspaceTab) => void;
  activeVariant: MobalyticsVariant | null;
  zoneChip: ReactNode;
  loadedBuild: MobalyticsBuild | null;
  activeVariantIdx: number;
  onSelectVariant: (idx: number) => void;
  t: TranslateFn;
}

function WorkspaceTabs({
  workspaceTab,
  onSelectTab,
  activeVariant,
  zoneChip,
  loadedBuild,
  activeVariantIdx,
  onSelectVariant,
  t,
}: WorkspaceTabsProps) {
  return (
    <div className="flex shrink-0 flex-nowrap items-center justify-between gap-2 overflow-x-auto border-b border-[#2a1618] bg-[#0c0709]/85 px-4 py-1.5 [scrollbar-width:none]">
      <div className="flex shrink-0 flex-nowrap items-center gap-1.5 whitespace-nowrap">
        <button
          onClick={() => onSelectTab("equipment")}
          className={tabButtonClass(workspaceTab === "equipment")}
        >
          <Shield className="h-3.5 w-3.5" />
          {t("nav.equipment")} {equipmentCountLabel(activeVariant)}
        </button>
        <button
          onClick={() => onSelectTab("skills")}
          className={tabButtonClass(workspaceTab === "skills")}
        >
          <Swords className="h-3.5 w-3.5" />
          {t("nav.skills")} {skillsCountLabel(activeVariant)}
        </button>
        <button
          onClick={() => onSelectTab("tree")}
          className={tabButtonClass(workspaceTab === "tree")}
        >
          <Network className="h-3.5 w-3.5" />
          {t("nav.passive_tree")}
        </button>
        {zoneChip}
      </div>

      {loadedBuild && (
        <VariantSwitcher
          loadedBuild={loadedBuild}
          activeVariantIdx={activeVariantIdx}
          onSelectVariant={onSelectVariant}
        />
      )}
    </div>
  );
}

function SupportButton({ className, t }: { className: string; t: TranslateFn }) {
  return (
    <div className={className}>
      <a
        href={SUPPORT_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-2 whitespace-nowrap rounded-md border border-[#b58a42]/80 bg-gradient-to-b from-[#24170c] to-[#150d07] px-4 py-1.5 text-xs font-semibold text-[#f2d291] shadow-[0_0_18px_rgba(223,186,120,0.14)] transition hover:border-[#ebd094] hover:from-[#2f1e0f] hover:to-[#1d120a] hover:text-[#fff0c9] hover:shadow-[0_0_24px_rgba(223,186,120,0.26)]"
        title={t("common.support_app")}
      >
        <Heart className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
        <span>{t("common.support_app")}</span>
      </a>
    </div>
  );
}

function variantActiveWeaponSet(activeVariant: MobalyticsVariant | null): number {
  return activeVariant?.passives?.active_weapon_set || 1;
}

function variantWeaponSetNodes(
  activeVariant: MobalyticsVariant | null
): Record<string, string[]> | undefined {
  return activeVariant?.passives?.weapon_set_nodes;
}

interface TreeTabContentProps {
  passiveRespec: PassiveRespecState;
  activeVariant: MobalyticsVariant | null;
  planIsStale: boolean;
  treeKey: string;
  treeClass: string;
  treeAscendancy: string;
  selectedPassiveIds: string[];
  treeLayout: TreeLayoutData | null;
  activePassiveHighlight: PassiveNodeHighlight | null;
  passivePlan: PassivePlan | null;
  onSelectElement: (el: AttachedBuildElement) => void;
  onClearPassiveHighlight: () => void;
  t: TranslateFn;
}

function TreeTabContent(props: TreeTabContentProps) {
  const activeWeaponSet = variantActiveWeaponSet(props.activeVariant);
  return (
    <div className="space-y-3">
      <PassiveRespecPanel
        respec={props.passiveRespec}
        activeWeaponSet={activeWeaponSet}
        stale={props.planIsStale}
      />
      <PassiveTreeCanvas
        key={props.treeKey}
        characterClass={props.treeClass}
        ascendancy={props.treeAscendancy}
        selectedIds={props.selectedPassiveIds}
        onSelectElement={props.onSelectElement}
        layoutData={props.treeLayout}
        highlightedNode={props.activePassiveHighlight}
        onClearHighlight={props.onClearPassiveHighlight}
        weaponSetNodes={variantWeaponSetNodes(props.activeVariant)}
        activeWeaponSet={activeWeaponSet}
        plan={props.passivePlan}
      />
      {props.passivePlan && <PassivePlanDetails plan={props.passivePlan} />}
      <SupportButton className="flex justify-center pb-2 pt-1" t={props.t} />
    </div>
  );
}

function EmptyWorkspace({
  onOpenTree,
  t,
}: {
  onOpenTree: () => void;
  t: TranslateFn;
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center text-center">
      <div className="mb-3 flex h-14 w-14 items-center justify-center rounded-full border border-[#5a2428] bg-[#140a0b] text-[#e2b66d]">
        <Sparkles className="h-6 w-6" />
      </div>
      <h2 className="font-display text-xl font-semibold text-[#f3e9dc]">
        {t("empty.title")}
      </h2>
      <p className="mt-2 max-w-md text-xs leading-relaxed text-[#9c8985]">
        {t("empty.body")}
      </p>
      <button
        onClick={onOpenTree}
        className="mt-4 inline-flex items-center gap-1.5 rounded border border-[#5c4527] bg-[#18110a] px-3.5 py-2 text-xs font-medium text-[#dfba78] transition hover:border-[#dfba78]"
      >
        <Network className="h-4 w-4" />
        {t("empty.open_tree")}
      </button>
    </div>
  );
}

function SpiritReadout({
  spirit,
  className,
  withTitle,
  ts,
}: {
  spirit: number;
  className: string;
  withTitle?: boolean;
  ts: ServerTextFn;
}) {
  const title = withTitle ? ts("Spirit") : undefined;
  return (
    <span className={className} title={title}>
      {ts("Spirit")}{" "}
      <strong className="font-semibold text-[#d8b8ff]">{Math.round(spirit)}</strong>
    </span>
  );
}

function OffenceHeaderMeta({
  boss,
  spirit,
  ts,
}: {
  boss: string | null | undefined;
  spirit: number | null;
  ts: ServerTextFn;
}) {
  if (boss) {
    return (
      <span className="truncate rounded bg-[#1a0f11] px-1 py-px text-[9px] normal-case tracking-normal text-[#b59f99]">
        {boss}
      </span>
    );
  }
  if (spirit == null) return null;
  return (
    <SpiritReadout
      spirit={spirit}
      className="shrink-0 font-mono text-[10px] normal-case tracking-normal text-[#9c8985]"
      ts={ts}
    />
  );
}

function DpsReadout({
  offence,
  t,
}: {
  offence: OffenceStats | undefined;
  t: TranslateFn;
}) {
  const dps = offence?.dps;
  if (dps == null) {
    return <span className="font-mono text-xs text-[#6f5d59]">—</span>;
  }
  const sourceName = offence?.dps_source || "PoB2";
  return (
    <span
      className="font-mono text-sm font-semibold leading-tight text-[#f3cf88]"
      title={t("stats.source", { name: sourceName })}
    >
      {Math.round(dps).toLocaleString()}
    </span>
  );
}

function MainSkillLabel({
  loadedBuild,
  locName,
  t,
}: {
  loadedBuild: MobalyticsBuild;
  locName: (name: string) => string;
  t: TranslateFn;
}) {
  if (!loadedBuild.main_skill) return null;
  const colorClass = loadedBuild.auto_main_skill ? "text-amber-300" : "text-[#8c7873]";
  return (
    <span
      className={`min-w-0 flex-1 truncate text-right text-[9.5px] ${colorClass}`}
      title={mainSkillTooltip(loadedBuild, locName, t)}
    >
      {locName(loadedBuild.main_skill)}
    </span>
  );
}

function NoBarrageRow({
  dps,
  t,
}: {
  dps: number | undefined;
  t: TranslateFn;
}) {
  if (!dps) return null;
  return (
    <div className="mt-0.5 text-[9.5px] text-[#8c7873]" title={t("stats.no_barrage_hint")}>
      {t("stats.no_barrage")}{" "}
      <strong className="font-mono text-[10.5px] font-semibold text-[#d9bd8a]">
        {Math.round(dps).toLocaleString()}
      </strong>
    </div>
  );
}

function FooterSpiritReadout({
  boss,
  spirit,
  ts,
}: {
  boss: string | null | undefined;
  spirit: number | null;
  ts: ServerTextFn;
}) {
  if (!boss || spirit == null) return null;
  return (
    <SpiritReadout
      spirit={spirit}
      className="shrink-0 font-mono text-[10.5px] text-[#9c8985]"
      withTitle
      ts={ts}
    />
  );
}

function readEnemyBoss(loadedBuild: MobalyticsBuild): string | null | undefined {
  return loadedBuild.pob_config?.enemy_is_boss;
}

function OffenceCard({
  loadedBuild,
  offence,
  spirit,
  locName,
  t,
  ts,
}: {
  loadedBuild: MobalyticsBuild;
  offence: OffenceStats | undefined;
  spirit: number | null;
  locName: (name: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}) {
  const boss = readEnemyBoss(loadedBuild);

  return (
    <div className="rounded-lg border border-[#2f1a1c] bg-[#0e0809]/95 px-2.5 py-1.5">
      <div className="flex items-center justify-between gap-1 text-[9.5px] font-medium uppercase tracking-wider text-[#8c7873]">
        <span>{t("stats.offence")}</span>
        <OffenceHeaderMeta boss={boss} spirit={spirit} ts={ts} />
      </div>
      <div className="mt-1 flex items-baseline justify-between gap-1.5">
        <div className="flex items-baseline gap-1">
          <DpsReadout offence={offence} t={t} />
          <span className="text-[9.5px] text-[#8c7873]">DPS</span>
        </div>
        <MainSkillLabel loadedBuild={loadedBuild} locName={locName} t={t} />
        <FooterSpiritReadout boss={boss} spirit={spirit} ts={ts} />
      </div>
      <NoBarrageRow dps={offence?.dps_without_barrage} t={t} />
    </div>
  );
}

function DefenceStatChip({
  value,
  title,
  label,
  valueClass,
}: {
  value: number | null | undefined;
  title: string;
  label: string;
  valueClass: string;
}) {
  if (value == null) return null;
  return (
    <span title={title}>
      <span className="font-sans text-[9.5px] text-[#8c7873]">{label} </span>
      <span className={valueClass}>{Math.round(value).toLocaleString()}</span>
    </span>
  );
}

function DefenceCard({
  defence,
  ts,
}: {
  defence: DefenceStats | undefined;
  ts: ServerTextFn;
}) {
  const ehp = positiveValue(defence?.ehp);
  const es = positiveValue(defence?.energy_shield);

  return (
    <div className="rounded-lg border border-[#2f1a1c] bg-[#0e0809]/95 px-2.5 py-1.5">
      <div className="flex items-center justify-between gap-1 text-[9.5px] font-medium uppercase tracking-wider text-[#8c7873]">
        <span>{ts("Defences")}</span>
        {ehp != null && (
          <span
            className="shrink-0 font-mono text-[10px] normal-case tracking-normal text-[#9c8985]"
            title={ts("Effective HP")}
          >
            EHP{" "}
            <strong className="font-semibold text-[#e6dfd7]">
              {Math.round(ehp).toLocaleString()}
            </strong>
          </span>
        )}
      </div>
      <div className="mt-1 flex flex-wrap items-baseline gap-x-2 gap-y-0.5 font-mono text-xs leading-tight">
        <DefenceStatChip
          value={defence?.life}
          title={ts("Life")}
          label={ts("Life")}
          valueClass="font-semibold text-[#ef8a8a]"
        />
        <DefenceStatChip
          value={es}
          title={ts("Energy Shield")}
          label="ES"
          valueClass="font-semibold text-[#8fc7f8]"
        />
      </div>
    </div>
  );
}

function ResistanceChip({
  row,
  t,
  ts,
}: {
  row: ResistanceRow;
  t: TranslateFn;
  ts: ServerTextFn;
}) {
  return (
    <span className="whitespace-nowrap" title={resistanceTitle(row, t, ts)}>
      <span className={`text-[9.5px] ${row.cls}`}>{row.lbl}</span>{" "}
      <span className={resistanceValueClass(row)}>{row.val}</span>
    </span>
  );
}

function ResistancesCard({
  resistances,
  resPen,
  t,
  ts,
}: {
  resistances: ResistanceStats | undefined;
  resPen: number | string | null | undefined;
  t: TranslateFn;
  ts: ServerTextFn;
}) {
  return (
    <div className="rounded-lg border border-[#2f1a1c] bg-[#0e0809]/95 px-2.5 py-1.5">
      <div className="flex items-center justify-between gap-1 text-[9.5px] font-medium uppercase tracking-wider text-[#8c7873]">
        <span>{ts("Resistances")}</span>
        {resPen != null && (
          <span
            className="shrink-0 rounded bg-[#180d0f] px-1 py-px font-mono text-[9px] normal-case tracking-normal text-[#a5918c]"
            title={t("stats.res_penalty_tip", { sync: t("nav.sync_pob") })}
          >
            {resPen}%
          </span>
        )}
      </div>
      {resistances ? (
        <div className="mt-1 flex items-baseline justify-between gap-1 font-mono text-[11px] leading-tight">
          {buildResistanceRows(resistances).map((row) => (
            <ResistanceChip key={row.lbl} row={row} t={t} ts={ts} />
          ))}
        </div>
      ) : (
        <div className="mt-1 font-mono text-xs text-[#6f5d59]">—</div>
      )}
    </div>
  );
}

interface LocalChangesBadgeProps {
  changes: OverlayLocalChange[];
  showLocalChanges: boolean;
  undoingLocal: boolean;
  onToggleLocalChanges: () => void;
  onUndoLocalChanges: () => void;
  locName: (name: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}

function LocalChangesBadge({
  changes,
  showLocalChanges,
  undoingLocal,
  onToggleLocalChanges,
  onUndoLocalChanges,
  locName,
  t,
  ts,
}: LocalChangesBadgeProps) {
  const undoLabel = undoingLocal ? "local.undoing" : "local.undo_all";
  return (
    <span
      className="rounded border border-[#7a5a1e] bg-[#1c1508] px-2 py-0.5 font-semibold text-[#e9cf94]"
      title={buildLocalChangesTooltip(changes, locName, t, ts)}
    >
      <button
        type="button"
        onClick={onToggleLocalChanges}
        aria-expanded={showLocalChanges}
        className="hover:text-[#f6ead9]"
      >
        {t("local.title", { n: changes.length })}
      </button>
      <button
        type="button"
        disabled={undoingLocal}
        onClick={onUndoLocalChanges}
        className="ml-1.5 border-l border-[#7a5a1e] pl-1.5 text-[#dfba78] hover:text-[#f6ead9] disabled:opacity-50"
      >
        {t(undoLabel)}
      </button>
    </span>
  );
}

function KeystoneChips({
  keystones,
  locName,
  locStat,
}: {
  keystones: { id?: string; name: string; stats: string[] }[];
  locName: (name: string) => string;
  locStat: (stat: string) => string;
}) {
  return keystones.map((k) => (
    <span
      key={k.name}
      title={(k.stats || []).map(locStat).join("\n")}
      className="rounded border border-[#4c3220] bg-[#160f0b] px-2 py-0.5 text-[#dfba78]"
    >
      {locName(k.name)}
    </span>
  ));
}

interface StatusBadgesRowProps {
  changes: OverlayLocalChange[];
  warnings: { text: string; detail: string }[];
  keystones: { id?: string; name: string; stats: string[] }[];
  showLocalChanges: boolean;
  undoingLocal: boolean;
  onToggleLocalChanges: () => void;
  onUndoLocalChanges: () => void;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}

function StatusBadgesRow(props: StatusBadgesRowProps) {
  const { changes, warnings, keystones } = props;
  if ([changes.length, warnings.length, keystones.length].every((n) => n === 0)) {
    return null;
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[10.5px]">
      {changes.length > 0 && (
        <LocalChangesBadge
          changes={changes}
          showLocalChanges={props.showLocalChanges}
          undoingLocal={props.undoingLocal}
          onToggleLocalChanges={props.onToggleLocalChanges}
          onUndoLocalChanges={props.onUndoLocalChanges}
          locName={props.locName}
          t={props.t}
          ts={props.ts}
        />
      )}
      {warnings.map((warning) => (
        <span
          key={warning.text}
          title={warning.detail}
          className="cursor-help rounded border border-[#7a4a1e]/80 bg-[#1c1008] px-2 py-0.5 font-medium text-[#f0a35c]"
        >
          {warning.text}
        </span>
      ))}
      <KeystoneChips keystones={keystones} locName={props.locName} locStat={props.locStat} />
    </div>
  );
}

function LocalChangesList({
  changes,
  locName,
  t,
  ts,
}: {
  changes: OverlayLocalChange[];
  locName: (name: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}) {
  return (
    <ul className="space-y-0.5 rounded border border-[#4a3720] bg-[#17100a] px-3 py-2 text-[11px] text-[#d6c9bf]">
      {changes.map((c, i) => (
        <li key={`${c.slot}-${c.at}-${i}`}>
          <span className="text-[#c9a86a]">{ts(c.slot_label)}:</span> {locName(c.item)}
          {c.replaced ? (
            <span className="text-[#8f7c77]">
              {" "}
              ({t("local.was", { name: locName(c.replaced) })})
            </span>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

function StatsCardsRow({
  loadedBuild,
  stats,
  locName,
  t,
  ts,
}: {
  loadedBuild: MobalyticsBuild;
  stats: PoBCalculatedStats;
  locName: (name: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}) {
  return (
    <div className="grid grid-cols-3 gap-2">
      <OffenceCard
        loadedBuild={loadedBuild}
        offence={stats.offence}
        spirit={positiveValue(stats.defence?.spirit)}
        locName={locName}
        t={t}
        ts={ts}
      />
      <DefenceCard defence={stats.defence} ts={ts} />
      <ResistancesCard
        resistances={stats.resistances}
        resPen={loadedBuild.pob_config?.resistance_penalty}
        t={t}
        ts={ts}
      />
    </div>
  );
}

interface StatsSummaryGridProps {
  loadedBuild: MobalyticsBuild;
  stats: PoBCalculatedStats;
  activeVariant: MobalyticsVariant;
  showLocalChanges: boolean;
  undoingLocal: boolean;
  onToggleLocalChanges: () => void;
  onUndoLocalChanges: () => void;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}

function readLocalChanges(loadedBuild: MobalyticsBuild): OverlayLocalChange[] {
  return loadedBuild.local_changes ?? [];
}

function readKeystones(
  variant: MobalyticsVariant
): { id?: string; name: string; stats: string[] }[] {
  return variant.passives?.keystones ?? [];
}

function MaybeLocalChangesList({
  visible,
  changes,
  locName,
  t,
  ts,
}: {
  visible: boolean;
  changes: OverlayLocalChange[];
  locName: (name: string) => string;
  t: TranslateFn;
  ts: ServerTextFn;
}) {
  if (!visible || changes.length === 0) return null;
  return <LocalChangesList changes={changes} locName={locName} t={t} ts={ts} />;
}

function StatsSummaryGrid(props: StatsSummaryGridProps) {
  const { loadedBuild, stats, activeVariant, showLocalChanges, t, ts } = props;
  const changes = readLocalChanges(loadedBuild);

  return (
    <div className="mb-1.5 space-y-1.5">
      <StatsCardsRow
        loadedBuild={loadedBuild}
        stats={stats}
        locName={props.locName}
        t={t}
        ts={ts}
      />
      <StatusBadgesRow
        changes={changes}
        warnings={resourceWarnings(stats, t)}
        keystones={readKeystones(activeVariant)}
        showLocalChanges={showLocalChanges}
        undoingLocal={props.undoingLocal}
        onToggleLocalChanges={props.onToggleLocalChanges}
        onUndoLocalChanges={props.onUndoLocalChanges}
        locName={props.locName}
        locStat={props.locStat}
        t={t}
        ts={ts}
      />
      <MaybeLocalChangesList
        visible={showLocalChanges}
        changes={changes}
        locName={props.locName}
        t={t}
        ts={ts}
      />
    </div>
  );
}

function BuildTabPanel({
  workspaceTab,
  activeVariant,
  activeSessionId,
  activeVariantIdx,
  onSelectElement,
}: {
  workspaceTab: WorkspaceTab;
  activeVariant: MobalyticsVariant;
  activeSessionId: string | null;
  activeVariantIdx: number;
  onSelectElement: (el: AttachedBuildElement) => void;
}) {
  if (workspaceTab === "equipment") {
    return (
      <EquipmentPaperdoll
        items={activeVariant.items}
        swapItems={activeVariant.swap_items}
        activeWeaponSet={activeVariant.weapon_set}
        sessionId={activeSessionId}
        variantIdx={activeVariantIdx}
        onSelectElement={onSelectElement}
      />
    );
  }
  return (
    <SkillsGrid
      sessionId={activeSessionId}
      variantIdx={activeVariantIdx}
      skills={activeVariant.skills}
      gemRequirements={activeVariant.gem_requirements}
      onSelectElement={onSelectElement}
    />
  );
}

interface WorkspaceBodyProps extends ChatInterfaceWorkspaceProps {
  localChanges: LocalChangesToggleState;
}

function WorkspaceBuildContent(props: WorkspaceBodyProps) {
  const { loadedBuild, activeVariant } = props;
  if (!loadedBuild || !activeVariant) {
    return <EmptyWorkspace onOpenTree={() => props.onSelectTab("tree")} t={props.t} />;
  }
  const stats = loadedBuild.pob_stats;

  return (
    <div className="mx-auto flex w-full max-w-[600px] flex-col">
      {hasPobStats(stats) && (
        <StatsSummaryGrid
          loadedBuild={loadedBuild}
          stats={stats}
          activeVariant={activeVariant}
          showLocalChanges={props.localChanges.showLocalChanges}
          undoingLocal={props.undoingLocal}
          onToggleLocalChanges={props.localChanges.onToggleLocalChanges}
          onUndoLocalChanges={props.onUndoLocalChanges}
          locName={props.locName}
          locStat={props.locStat}
          t={props.t}
          ts={props.ts}
        />
      )}
      <BuildTabPanel
        workspaceTab={props.workspaceTab}
        activeVariant={activeVariant}
        activeSessionId={props.activeSessionId}
        activeVariantIdx={props.activeVariantIdx}
        onSelectElement={props.onSelectElement}
      />
      <SupportButton className="mt-1.5 flex justify-center pb-1" t={props.t} />
    </div>
  );
}

function WorkspaceBody(props: WorkspaceBodyProps) {
  if (props.workspaceTab === "tree") {
    return (
      <TreeTabContent
        passiveRespec={props.passiveRespec}
        activeVariant={props.activeVariant}
        planIsStale={props.planIsStale}
        treeKey={props.treeKey}
        treeClass={props.treeClass}
        treeAscendancy={props.treeAscendancy}
        selectedPassiveIds={props.selectedPassiveIds}
        treeLayout={props.treeLayout}
        activePassiveHighlight={props.activePassiveHighlight}
        passivePlan={props.passivePlan}
        onSelectElement={props.onSelectElement}
        onClearPassiveHighlight={props.onClearPassiveHighlight}
        t={props.t}
      />
    );
  }
  return <WorkspaceBuildContent {...props} />;
}

function ChatInterfaceWorkspace(props: ChatInterfaceWorkspaceProps) {
  const [showLocalChanges, setShowLocalChanges] = useState(false);
  const handleToggleLocalChanges = useCallback(() => {
    setShowLocalChanges((v) => !v);
  }, []);

  return (
    <div className="flex min-w-0 flex-1 flex-col">
      <WorkspaceHeader
        mobaUrl={props.mobaUrl}
        mobaLoading={props.mobaLoading}
        mobaError={props.mobaError}
        overlayLaunching={props.overlayLaunching}
        overlayStatus={props.overlayStatus}
        memSummary={props.memSummary}
        updateBadge={props.updateBadge}
        onToggleSidebar={props.onToggleSidebar}
        onMobaUrlChange={props.onMobaUrlChange}
        onLoadMobalytics={props.onLoadMobalytics}
        onSyncLocalPoB={props.onSyncLocalPoB}
        onLaunchOverlay={props.onLaunchOverlay}
        onOpenMemory={props.onOpenMemory}
        onOpenSettings={props.onOpenSettings}
        onHideBuildStage={props.onHideBuildStage}
        t={props.t}
      />
      <WorkspaceTabs
        workspaceTab={props.workspaceTab}
        onSelectTab={props.onSelectTab}
        activeVariant={props.activeVariant}
        zoneChip={props.zoneChip}
        loadedBuild={props.loadedBuild}
        activeVariantIdx={props.activeVariantIdx}
        onSelectVariant={props.onSelectVariant}
        t={props.t}
      />
      <div className="flex-1 overflow-y-auto px-4 py-2">
        <WorkspaceBody
          {...props}
          localChanges={{ showLocalChanges, onToggleLocalChanges: handleToggleLocalChanges }}
        />
      </div>
    </div>
  );
}

export default React.memo(ChatInterfaceWorkspace);
