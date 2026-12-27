"use client";

import { useEffect, useState } from "react";
import { BookmarkCheck, BookOpen, Plus, Save, Trash2, X } from "lucide-react";
import { type BuildGuide, type CharacterMemory, type ParsedPoEItem } from "@/lib/api";
import { useI18n, useLocalizedGameTexts } from "@/lib/i18n";
import { ModalDialogFrame, useBuildGuide } from "./MobalyticsPanel";

// The AI reads this many characters (MEMORY_NOTES_MAX_CHARS in backend/app/agent.py)
const NOTES_MAX = 2000;
const FIELD_CLS =
  "w-full rounded border border-[#3a1e20] bg-[#070506] px-3 py-2 text-[#f3e9dc] focus:border-[#9a2c2c] focus:outline-none";

interface BuildMemoryModalProps {
  isOpen: boolean;
  sessionId: string | null;
  sessionTitle: string;
  memory: CharacterMemory;
  onClose: () => void;
  onSave: (title: string, memory: CharacterMemory) => Promise<void>;
}

interface MemoryDraft {
  title: string;
  className: string;
  ascendancy: string;
  stage: string;
  skillsText: string;
  passiveNodes: string[];
  items: ParsedPoEItem[];
  notes: string;
}

function createDraftFromProps(sessionTitle: string, memory: CharacterMemory): MemoryDraft {
  return {
    title: sessionTitle,
    className: memory.class_name || "",
    ascendancy: memory.ascendancy || "",
    stage: memory.level_or_stage || "",
    skillsText: (memory.main_skills || []).join(", "),
    passiveNodes: memory.passive_nodes || [],
    items: memory.equipped_items || [],
    notes: memory.notes || "",
  };
}

function buildUpdatedMemory(draft: MemoryDraft): CharacterMemory {
  return {
    class_name: draft.className.trim(),
    ascendancy: draft.ascendancy.trim(),
    level_or_stage: draft.stage.trim(),
    main_skills: draft.skillsText
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean),
    equipped_items: draft.items,
    passive_nodes: draft.passiveNodes,
    notes: draft.notes.trim(),
  };
}

function MemoryGuideBanner({ guide }: { guide: BuildGuide }) {
  const { t } = useI18n();
  const heading = [...new Set([guide.name, guide.stages[guide.stage]])].filter(Boolean).join(" · ");
  return (
    <div className="flex items-start gap-2 rounded border border-[#5c4527]/60 bg-[#19120b] px-3 py-2">
      <BookOpen className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
      <div className="min-w-0">
        <div className="break-words font-semibold text-[#dfba78]">{heading}</div>
        <div className="text-[#b8a5a1]">{t("memory.guide")}</div>
      </div>
    </div>
  );
}

function MemoryTextField({
  label,
  value,
  placeholder,
  inputClassName = FIELD_CLS,
  onChange,
}: {
  label: string;
  value: string;
  placeholder?: string;
  inputClassName?: string;
  onChange: (next: string) => void;
}) {
  return (
    <div>
      <label className="mb-1 block text-[#b8a5a1]">{label}</label>
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className={inputClassName}
      />
    </div>
  );
}

function PassiveNodesEditor({
  nodes,
  locName,
  onChange,
}: {
  nodes: string[];
  locName: (s: string) => string;
  onChange: (next: string[]) => void;
}) {
  const { t } = useI18n();
  const [newNode, setNewNode] = useState("");

  const handleAddNode = () => {
    const clean = newNode.trim();
    if (!clean) return;
    if (!nodes.some((n) => n.toLowerCase() === clean.toLowerCase())) {
      onChange([...nodes, clean]);
    }
    setNewNode("");
  };

  return (
    <div>
      <label className="mb-1.5 block text-[#b8a5a1]">{t("memory.nodes", { n: nodes.length })}</label>
      <div className="mb-2 flex flex-wrap gap-1.5">
        {nodes.map((node) => (
          <span
            key={node}
            className="inline-flex items-center gap-1 rounded border border-[#5c4527]/60 bg-[#19120b] px-2 py-1 text-[#dfba78]"
          >
            {locName(node)}
            <button
              type="button"
              onClick={() => onChange(nodes.filter((n) => n !== node))}
              className="opacity-70 hover:opacity-100"
              aria-label={t("common.remove", { name: locName(node) })}
            >
              <X className="h-3 w-3" />
            </button>
          </span>
        ))}
        {nodes.length === 0 && <span className="text-[#7c6a66]">{t("memory.nodes_empty")}</span>}
      </div>
      <div className="flex gap-2">
        <input
          value={newNode}
          onChange={(e) => setNewNode(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              handleAddNode();
            }
          }}
          placeholder={t("memory.node_placeholder")}
          className="flex-1 rounded border border-[#3a1e20] bg-[#070506] px-3 py-1.5 text-[#f3e9dc] focus:border-[#9a2c2c] focus:outline-none"
        />
        <button
          type="button"
          onClick={handleAddNode}
          className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-3 py-1.5 text-[#dfba78] hover:border-[#9a2c2c]"
        >
          <Plus className="h-3.5 w-3.5" /> {t("common.add")}
        </button>
      </div>
    </div>
  );
}

function EquippedItemsEditor({
  items,
  locName,
  onRemove,
}: {
  items: ParsedPoEItem[];
  locName: (s: string) => string;
  onRemove: (idx: number) => void;
}) {
  const { t, ts } = useI18n();
  return (
    <div>
      <label className="mb-1.5 block text-[#b8a5a1]">{t("memory.items", { n: items.length })}</label>
      {items.length === 0 ? (
        <div className="rounded border border-[#2c1618] bg-[#090607] p-3 text-[#7c6a66]">
          {t("memory.items_empty")}
        </div>
      ) : (
        <div className="grid gap-2 sm:grid-cols-2">
          {items.map((item, idx) => (
            <div
              key={`${item.name}-${idx}`}
              className="flex items-start justify-between gap-2 rounded border border-[#331a1c] bg-[#120a0b] p-2.5"
            >
              <div className="min-w-0">
                <div className="truncate font-semibold text-[#dfba78]">
                  {locName(item.name || item.base_type || "")}
                </div>
                <div className="text-[11px] text-[#9e8c88]">
                  {ts(item.rarity || "")} {locName(item.base_type || "")}
                </div>
                {item.dps && (
                  <div className="mt-1 font-mono text-[11px] text-[#e6ddd4]">
                    DPS: {item.dps.total_dps} (p:{item.dps.physical_dps} / e:{item.dps.elemental_dps})
                  </div>
                )}
              </div>
              <button
                type="button"
                onClick={() => onRemove(idx)}
                className="rounded p-1 text-[#8c7470] hover:bg-[#240e10] hover:text-[#f2a7a7]"
                title={t("memory.item_remove")}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function BuildMemoryModal({
  isOpen,
  sessionId,
  sessionTitle,
  memory,
  onClose,
  onSave,
}: BuildMemoryModalProps) {
  const { t } = useI18n();
  const [draft, setDraft] = useState<MemoryDraft>(() => createDraftFromProps(sessionTitle, memory));
  const [saving, setSaving] = useState(false);
  const [guide] = useBuildGuide(sessionId, 0, isOpen);

  const namesToLocalize = [
    ...draft.passiveNodes,
    ...draft.items.flatMap((item) => [item.name, item.base_type]),
  ].filter((name): name is string => Boolean(name));
  const { locName } = useLocalizedGameTexts(namesToLocalize, []);

  useEffect(() => {
    if (isOpen) setDraft(createDraftFromProps(sessionTitle, memory));
  }, [isOpen, sessionTitle, memory]);

  if (!isOpen) return null;

  const patchDraft = (patch: Partial<MemoryDraft>) =>
    setDraft((prev) => ({ ...prev, ...patch }));

  const handleSave = async () => {
    setSaving(true);
    try {
      await onSave(draft.title.trim() || sessionTitle, buildUpdatedMemory(draft));
      onClose();
    } finally {
      setSaving(false);
    }
  };

  return (
    <ModalDialogFrame
      panelClassName="flex max-h-[88vh] max-w-2xl flex-col"
      icon={<BookmarkCheck className="h-5 w-5 text-[#dfba78]" />}
      title={t("nav.build_memory")}
      subtitle={t("memory.body")}
      closeLabel={t("settings.close")}
      onClose={onClose}
    >
      <div className="flex-1 space-y-4 overflow-y-auto p-5 text-xs">
        {guide && <MemoryGuideBanner guide={guide} />}
        <MemoryTextField
          label={t("memory.session")}
          value={draft.title}
          inputClassName={`${FIELD_CLS} text-sm`}
          onChange={(title) => patchDraft({ title })}
        />

        <div className="grid gap-3 sm:grid-cols-3">
          <MemoryTextField
            label={t("memory.class")}
            value={draft.className}
            placeholder="Ranger"
            onChange={(className) => patchDraft({ className })}
          />
          <MemoryTextField
            label={t("memory.ascendancy")}
            value={draft.ascendancy}
            placeholder="Deadeye"
            onChange={(ascendancy) => patchDraft({ ascendancy })}
          />
          <MemoryTextField
            label={t("memory.stage")}
            value={draft.stage}
            placeholder="Lv 82 • T15 Maps"
            onChange={(stage) => patchDraft({ stage })}
          />
        </div>

        <MemoryTextField
          label={t("memory.skills")}
          value={draft.skillsText}
          placeholder="Lightning Arrow, Lightning Rod, Herald of Thunder"
          onChange={(skillsText) => patchDraft({ skillsText })}
        />

        <PassiveNodesEditor
          nodes={draft.passiveNodes}
          locName={locName}
          onChange={(passiveNodes) => patchDraft({ passiveNodes })}
        />

        <EquippedItemsEditor
          items={draft.items}
          locName={locName}
          onRemove={(idx) => patchDraft({ items: draft.items.filter((_, i) => i !== idx) })}
        />

        <div>
          <label className="mb-1 block text-[#b8a5a1]">
            {t("memory.notes")}
            <span
              className={`float-right ${draft.notes.length > NOTES_MAX ? "text-[#f2a7a7]" : "text-[#7c6a66]"}`}
            >
              {draft.notes.length} / {NOTES_MAX}
            </span>
          </label>
          <textarea
            value={draft.notes}
            onChange={(e) => patchDraft({ notes: e.target.value })}
            rows={3}
            maxLength={NOTES_MAX}
            placeholder={t("memory.notes_placeholder")}
            className="w-full rounded border border-[#3a1e20] bg-[#070506] p-2.5 text-[#f3e9dc] placeholder:text-[#695552] focus:border-[#9a2c2c] focus:outline-none"
          />
        </div>
      </div>

      <div className="flex items-center justify-end gap-2.5 border-t border-[#2a1618] px-5 py-3.5">
        <button
          type="button"
          onClick={onClose}
          className="rounded border border-[#3a1e20] bg-[#130a0b] px-3.5 py-2 text-xs text-[#d1c5be] hover:border-[#7a2a2e]"
        >
          {t("common.cancel")}
        </button>
        <button
          type="button"
          onClick={() => void handleSave()}
          disabled={saving}
          className="inline-flex items-center gap-1.5 rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] px-4 py-2 text-xs font-semibold text-white shadow-[0_0_14px_rgba(181,53,53,0.3)] hover:brightness-110 disabled:opacity-50"
        >
          <Save className="h-3.5 w-3.5" />
          {t(saving ? "memory.saving" : "memory.save")}
        </button>
      </div>
    </ModalDialogFrame>
  );
}
