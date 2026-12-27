"use client";

import React from "react";
import { X } from "lucide-react";
import type {
  CharacterMemory,
  OverlayComparisonResult,
  OverlayLocalChangeResponse,
} from "@/lib/api";
import BuildMemoryModal from "./BuildMemoryModal";
import ItemPasteModal from "./ItemPasteModal";
import SettingsModal from "./SettingsModal";
import type { TranslateFn } from "./_ChatInterfaceHelpers";

export interface ChatInterfaceModalsProps {
  itemModalOpen: boolean;
  onCloseItemModal: () => void;
  onInsertItem: (rawItemText: string) => void;
  buildSessionId: string | null;
  onEquipped: (res: OverlayLocalChangeResponse) => void;
  onAskAI: (comparison: OverlayComparisonResult) => void;
  askAIDisabled: boolean;
  settingsOpen: boolean;
  settingsAtUsage: boolean;
  onCloseSettings: () => void;
  memoryModalOpen: boolean;
  activeSessionId: string | null;
  activeTitle: string;
  activeMemory: CharacterMemory;
  onCloseMemory: () => void;
  onSaveMemory: (newTitle: string, newMemory: CharacterMemory) => Promise<void>;
  lightboxImage: string | null;
  onCloseLightbox: () => void;
  t: TranslateFn;
}

interface ImageLightboxProps {
  imageSrc: string;
  onClose: () => void;
  t: TranslateFn;
}

function ImageLightbox({ imageSrc, onClose, t }: ImageLightboxProps) {
  return (
    <div
      role="dialog"
      aria-modal="true"
      onClick={onClose}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-6 backdrop-blur-sm"
    >
      <button
        type="button"
        onClick={onClose}
        aria-label={t("chat.img_close")}
        className="absolute right-5 top-5 rounded-full border border-[#4a2023] bg-[#1b0e10] p-2 text-[#e8dcd5] hover:border-[#dfba78] hover:text-white"
      >
        <X className="h-5 w-5" />
      </button>
      <img
        src={imageSrc}
        alt=""
        onClick={(e) => e.stopPropagation()}
        className="max-h-[90vh] max-w-[92vw] rounded-lg border border-[#4a2023] object-contain shadow-2xl"
      />
    </div>
  );
}

function ChatInterfaceModals({
  itemModalOpen,
  onCloseItemModal,
  onInsertItem,
  buildSessionId,
  onEquipped,
  onAskAI,
  askAIDisabled,
  settingsOpen,
  settingsAtUsage,
  onCloseSettings,
  memoryModalOpen,
  activeSessionId,
  activeTitle,
  activeMemory,
  onCloseMemory,
  onSaveMemory,
  lightboxImage,
  onCloseLightbox,
  t,
}: ChatInterfaceModalsProps) {
  return (
    <>
      <ItemPasteModal
        isOpen={itemModalOpen}
        onClose={onCloseItemModal}
        onInsert={onInsertItem}
        buildSessionId={buildSessionId}
        onEquipped={onEquipped}
        onAskAI={onAskAI}
        askAIDisabled={askAIDisabled}
      />

      <SettingsModal
        isOpen={settingsOpen}
        showUsage={settingsAtUsage}
        onClose={onCloseSettings}
      />

      <BuildMemoryModal
        isOpen={memoryModalOpen}
        sessionId={activeSessionId}
        sessionTitle={activeTitle}
        memory={activeMemory}
        onClose={onCloseMemory}
        onSave={onSaveMemory}
      />

      {lightboxImage && (
        <ImageLightbox imageSrc={lightboxImage} onClose={onCloseLightbox} t={t} />
      )}
    </>
  );
}

export default React.memo(ChatInterfaceModals);
