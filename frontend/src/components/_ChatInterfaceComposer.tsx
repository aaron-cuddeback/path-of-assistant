"use client";

import React, {
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type KeyboardEvent,
  type RefObject,
} from "react";
import {
  ClipboardPaste,
  ImagePlus,
  Loader2,
  Send,
  Shield,
  Square,
  Swords,
  X,
} from "lucide-react";
import type { AttachedBuildElement, MobalyticsBuild, ParsedPoEItem } from "@/lib/api";
import { classifyClipboardPaste } from "@/lib/chatDropPaste";
import ChatToolbar from "./ChatToolbar";
import CliQuotaAlert from "./CliQuotaAlert";
import {
  MAX_ATTACHED_IMAGES,
  type TranslateFn,
  formatPastedItemStatBadge,
  isPoeItemText,
  rarityTheme,
} from "./_ChatInterfaceHelpers";

export interface ComposerHandle {
  focus: () => void;
  insertText: (rawText: string) => void;
  clearInput: () => void;
}

export interface ChatInterfaceComposerProps {
  buildStageOpen: boolean;
  loadedBuild: MobalyticsBuild | null;
  undoingLocal: boolean;
  isStreaming: boolean;
  settingsOpen: boolean;
  isDragOver: boolean;
  attachedElements: AttachedBuildElement[];
  attachedImages: string[];
  imageNotice: string | null;
  composerPlaceholder: string;
  imageInputRef: RefObject<HTMLInputElement | null>;
  onOpenItemModal: () => void;
  onUndoLocalChanges: () => void;
  onOpenUsageSettings: () => void;
  onRemovePastedElement: (cardId: unknown) => void;
  onRemoveBuildElement: (kind: AttachedBuildElement["kind"], name: string) => void;
  onOpenLightbox: (dataUrl: string) => void;
  onRemoveImage: (idx: number) => void;
  onDismissImageNotice: () => void;
  onAttachImageFiles: (files: File[]) => void;
  onAttachPastedItemText: (rawItemText: string) => void;
  onStop: () => void;
  onSend: (overrideText?: string) => void;
  shownSubtitle: (subtitle: string) => string;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
}

interface PastedItemChipProps {
  element: AttachedBuildElement;
  onRemove: (cardId: unknown) => void;
  shownSubtitle: (subtitle: string) => string;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
}

function PastedItemIcon({
  isParsing,
  hasDps,
}: {
  isParsing: boolean;
  hasDps: boolean;
}) {
  if (isParsing) return <Loader2 className="h-4 w-4 animate-spin" />;
  if (hasDps) return <Swords className="h-4 w-4" />;
  return <Shield className="h-4 w-4" />;
}

function PastedItemStatRow({
  statBadge,
  modsCount,
  badgeClass,
  t,
}: {
  statBadge: string | null;
  modsCount: number;
  badgeClass: string;
  t: TranslateFn;
}) {
  if (!statBadge) return null;
  return (
    <div className="mt-0.5 flex items-center gap-1.5">
      <span
        className={`inline-block rounded border px-1.5 py-0.5 font-mono text-[10px] leading-none ${badgeClass}`}
      >
        {statBadge}
      </span>
      {modsCount > 0 && (
        <span className="text-[10px] text-[#7f6d6a]">
          {t("chat.mods", { n: modsCount })}
        </span>
      )}
    </div>
  );
}

function PastedItemChip({
  element,
  onRemove,
  shownSubtitle,
  locName,
  locStat,
  t,
}: PastedItemChipProps) {
  const parsed = element.data?.parsed as ParsedPoEItem | undefined;
  const theme = rarityTheme(parsed?.rarity);
  const mods = parsed?.mods ?? [];
  const titleText = mods.slice(0, 6).map(locStat).join("\n") || shownSubtitle(element.subtitle);

  return (
    <div
      title={titleText}
      className={`group relative flex min-w-[190px] max-w-[260px] items-center gap-2.5 rounded-lg border p-2 pr-7 shadow-[0_4px_14px_rgba(0,0,0,0.45)] transition ${theme.border} ${theme.bg}`}
    >
      <div
        className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-md border ${theme.badge}`}
      >
        <PastedItemIcon isParsing={Boolean(element.data?.parsing)} hasDps={Boolean(parsed?.dps)} />
      </div>

      <div className="min-w-0 flex-1">
        <div className={`truncate text-xs font-semibold leading-snug ${theme.title}`}>
          {locName(element.name)}
        </div>
        <div className="truncate text-[11px] text-[#9e8c88]">
          {shownSubtitle(element.subtitle)}
        </div>
        <PastedItemStatRow
          statBadge={formatPastedItemStatBadge(parsed)}
          modsCount={mods.length}
          badgeClass={theme.badge}
          t={t}
        />
      </div>

      <button
        type="button"
        onClick={() => onRemove(element.data?.card_id)}
        aria-label={t("common.remove", { name: locName(element.name) })}
        className="absolute right-1.5 top-1.5 rounded-full p-0.5 text-[#9c8985] transition hover:bg-black/40 hover:text-white"
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

interface BuildElementChipProps {
  element: AttachedBuildElement;
  onRemove: (kind: AttachedBuildElement["kind"], name: string) => void;
  locName: (name: string) => string;
}

function BuildElementChip({ element, onRemove, locName }: BuildElementChipProps) {
  return (
    <div className="inline-flex items-center gap-1.5 rounded border border-[#7a5828]/70 bg-[#1a110a] py-1 pl-1.5 pr-2 text-xs text-[#f3dca4]">
      {element.icon_url && (
        <img
          src={element.icon_url}
          alt={element.name}
          className="h-5 w-5 rounded border border-[#3a1c1e] bg-[#080506] object-contain"
        />
      )}
      <span className="max-w-[150px] truncate font-medium">{locName(element.name)}</span>
      <button
        type="button"
        onClick={() => onRemove(element.kind, element.name)}
        className="text-[#a88e68] hover:text-white"
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

interface AttachedElementsListProps {
  attachedElements: AttachedBuildElement[];
  onRemovePastedElement: (cardId: unknown) => void;
  onRemoveBuildElement: (kind: AttachedBuildElement["kind"], name: string) => void;
  shownSubtitle: (subtitle: string) => string;
  locName: (name: string) => string;
  locStat: (stat: string) => string;
  t: TranslateFn;
}

function elementCardKey(el: AttachedBuildElement, idx: number): string {
  const rawId = el.data?.card_id;
  return rawId ? String(rawId) : `${el.kind}-${el.name}-${idx}`;
}

function AttachedElementsList({
  attachedElements,
  onRemovePastedElement,
  onRemoveBuildElement,
  shownSubtitle,
  locName,
  locStat,
  t,
}: AttachedElementsListProps) {
  if (attachedElements.length === 0) return null;

  return (
    <div className="mb-2.5 flex flex-wrap gap-2">
      {attachedElements.map((el, idx) => {
        const key = elementCardKey(el, idx);
        if (el.data?.source === "pasted_item") {
          return (
            <PastedItemChip
              key={key}
              element={el}
              onRemove={onRemovePastedElement}
              shownSubtitle={shownSubtitle}
              locName={locName}
              locStat={locStat}
              t={t}
            />
          );
        }
        return (
          <BuildElementChip
            key={key}
            element={el}
            onRemove={onRemoveBuildElement}
            locName={locName}
          />
        );
      })}
    </div>
  );
}

interface AttachedImagesStripProps {
  attachedImages: string[];
  onOpenLightbox: (dataUrl: string) => void;
  onRemoveImage: (idx: number) => void;
  t: TranslateFn;
}

function AttachedImagesStrip({
  attachedImages,
  onOpenLightbox,
  onRemoveImage,
  t,
}: AttachedImagesStripProps) {
  if (attachedImages.length === 0) return null;

  return (
    <div className="mb-2.5 flex flex-wrap gap-2">
      {attachedImages.map((dataUrl, idx) => (
        <div key={idx} className="group relative">
          <button
            type="button"
            onClick={() => onOpenLightbox(dataUrl)}
            className="block overflow-hidden rounded-md border border-[#4a2023] transition hover:border-[#dfba78]"
            title={t("chat.img_enlarge")}
          >
            <img
              src={dataUrl}
              alt={t("chat.img_alt", { n: idx + 1 })}
              className="h-14 w-14 object-cover"
            />
          </button>
          <button
            type="button"
            onClick={() => onRemoveImage(idx)}
            aria-label={t("chat.img_remove")}
            className="absolute -right-1.5 -top-1.5 rounded-full border border-[#4a2023] bg-[#1b0e10] p-0.5 text-[#9c8985] transition hover:bg-black/80 hover:text-white"
          >
            <X className="h-3 w-3" />
          </button>
        </div>
      ))}
    </div>
  );
}

interface ImageNoticeBannerProps {
  imageNotice: string | null;
  onDismiss: () => void;
  t: TranslateFn;
}

function ImageNoticeBanner({ imageNotice, onDismiss, t }: ImageNoticeBannerProps) {
  if (!imageNotice) return null;

  return (
    <div className="mb-2 flex items-center justify-between rounded border border-[#7a5828]/50 bg-[#20140a] px-2.5 py-1 text-[11px] text-[#e7c587]">
      <span>{imageNotice}</span>
      <button
        type="button"
        onClick={onDismiss}
        className="ml-2 text-[#b89760] hover:text-white"
        aria-label={t("chat.dismiss")}
      >
        <X className="h-3 w-3" />
      </button>
    </div>
  );
}

interface ComposerActionButtonProps {
  isStreaming: boolean;
  canSend: boolean;
  onStop: () => void;
  onSend: () => void;
  t: TranslateFn;
}

function ComposerActionButton({
  isStreaming,
  canSend,
  onStop,
  onSend,
  t,
}: ComposerActionButtonProps) {
  if (isStreaming) {
    return (
      <button
        type="button"
        onClick={onStop}
        className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#9e2b2b] bg-[#2c1113] text-[#f5d4d4]"
        title={t("chat.stop")}
      >
        <Square className="h-3.5 w-3.5 fill-current" />
      </button>
    );
  }
  return (
    <button
      type="button"
      onClick={onSend}
      disabled={!canSend}
      className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded bg-gradient-to-r from-[#8f2626] to-[#b53535] text-white shadow-[0_0_12px_rgba(181,53,53,0.3)] transition hover:brightness-110 disabled:opacity-40"
      title={t("chat.send")}
    >
      <Send className="h-4 w-4" />
    </button>
  );
}

interface ComposerInputRowProps {
  imageInputRef: RefObject<HTMLInputElement | null>;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  attachedImageCount: number;
  input: string;
  composerPlaceholder: string;
  isStreaming: boolean;
  canSend: boolean;
  onOpenItemModal: () => void;
  onAttachImageFiles: (files: File[]) => void;
  onInputChange: (value: string) => void;
  onKeyDown: (e: KeyboardEvent<HTMLTextAreaElement>) => void;
  onPaste: (e: ClipboardEvent<HTMLTextAreaElement>) => void;
  onStop: () => void;
  onSend: () => void;
  t: TranslateFn;
}

function handleFileInputChange(
  e: ChangeEvent<HTMLInputElement>,
  onAttachImageFiles: (files: File[]) => void
): void {
  const selected = Array.from(e.target.files ?? []);
  if (selected.length > 0) onAttachImageFiles(selected);
  e.target.value = "";
}

function ComposerAttachButtons({
  imageInputRef,
  attachedImageCount,
  onOpenItemModal,
  onAttachImageFiles,
  t,
}: {
  imageInputRef: RefObject<HTMLInputElement | null>;
  attachedImageCount: number;
  onOpenItemModal: () => void;
  onAttachImageFiles: (files: File[]) => void;
  t: TranslateFn;
}) {
  return (
    <>
      <input
        ref={imageInputRef}
        type="file"
        accept="image/png,image/jpeg,image/webp,image/gif"
        multiple
        className="hidden"
        onChange={(e) => handleFileInputChange(e, onAttachImageFiles)}
      />
      <button
        type="button"
        onClick={onOpenItemModal}
        className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#4a2023] bg-[#1b0e10] text-[#e2b66d] hover:border-[#8f2929]"
        title={t("chat.paste_tip")}
      >
        <ClipboardPaste className="h-4 w-4" />
      </button>
      <button
        type="button"
        onClick={() => imageInputRef.current?.click()}
        disabled={attachedImageCount >= MAX_ATTACHED_IMAGES}
        className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded border border-[#4a2023] bg-[#1b0e10] text-[#e2b66d] hover:border-[#8f2929] disabled:opacity-40"
        title={t("chat.img_attach")}
      >
        <ImagePlus className="h-4 w-4" />
      </button>
    </>
  );
}

function ComposerInputRow({
  imageInputRef,
  textareaRef,
  attachedImageCount,
  input,
  composerPlaceholder,
  isStreaming,
  canSend,
  onOpenItemModal,
  onAttachImageFiles,
  onInputChange,
  onKeyDown,
  onPaste,
  onStop,
  onSend,
  t,
}: ComposerInputRowProps) {
  return (
    <div className="flex items-end gap-2">
      <ComposerAttachButtons
        imageInputRef={imageInputRef}
        attachedImageCount={attachedImageCount}
        onOpenItemModal={onOpenItemModal}
        onAttachImageFiles={onAttachImageFiles}
        t={t}
      />

      <textarea
        ref={textareaRef}
        value={input}
        onChange={(e) => onInputChange(e.target.value)}
        onKeyDown={onKeyDown}
        onPaste={onPaste}
        rows={1}
        placeholder={composerPlaceholder}
        className="min-h-[40px] min-w-0 flex-1 resize-none break-words bg-transparent [scrollbar-color:#4a2225_transparent] [scrollbar-width:thin] px-1.5 py-2.5 text-sm leading-5 text-[#f3e9dc] placeholder:text-[#7f6966] focus:outline-none"
      />

      <ComposerActionButton
        isStreaming={isStreaming}
        canSend={canSend}
        onStop={onStop}
        onSend={onSend}
        t={t}
      />
    </div>
  );
}

function composerBoxClass(isDragOver: boolean): string {
  return isDragOver
    ? "border-2 border-dashed border-[#dfba78] bg-[#1e1012]"
    : "border-[#452124] bg-[#0f090a] focus-within:border-[#9a2c2c]";
}

const MIN_TEXTAREA_HEIGHT = 40;
const MAX_TEXTAREA_HEIGHT = 200;

function fitTextareaHeight(el: HTMLTextAreaElement): void {
  el.style.height = "auto";
  const needed = el.scrollHeight;
  el.style.height = `${Math.min(MAX_TEXTAREA_HEIGHT, Math.max(MIN_TEXTAREA_HEIGHT, needed))}px`;
  el.style.overflowY = needed > MAX_TEXTAREA_HEIGHT ? "auto" : "hidden";
}

function useTextareaAutosize(
  textareaRef: RefObject<HTMLTextAreaElement | null>,
  input: string,
  composerPlaceholder: string
): void {
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    fitTextareaHeight(el);
    let width = el.clientWidth;
    const observer = new ResizeObserver(() => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      fitTextareaHeight(el);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [textareaRef, input, composerPlaceholder]);
}

function readClipboardItems(
  e: ClipboardEvent<HTMLTextAreaElement>
): DataTransferItem[] | undefined {
  const items = e.clipboardData?.items;
  return items ? Array.from(items) : undefined;
}

function appendComposerText(prev: string, rawText: string): string {
  return prev.trim() ? `${prev.trim()}\n\n${rawText}` : rawText;
}

function prependComposerText(prev: string, text: string): string {
  return prev.startsWith(text) ? prev : text + prev;
}

function isEnterSendKey(e: KeyboardEvent<HTMLTextAreaElement>): boolean {
  return e.key === "Enter" && !e.shiftKey;
}

function hasComposerPayload(
  input: string,
  attachedElements: AttachedBuildElement[],
  attachedImages: string[]
): boolean {
  if (input.trim()) return true;
  if (attachedElements.length > 0) return true;
  return attachedImages.length > 0;
}

function resolveSendText(
  input: string,
  attachedElements: AttachedBuildElement[],
  attachedImages: string[]
): string | null {
  if (!hasComposerPayload(input, attachedElements, attachedImages)) return null;
  return input.trim();
}

function dispatchClipboardPaste(
  e: ClipboardEvent<HTMLTextAreaElement>,
  onAttachImageFiles: (files: File[]) => void,
  onAttachPastedItemText: (rawItemText: string) => void
): void {
  const plainText = e.clipboardData?.getData("text/plain") || "";
  const result = classifyClipboardPaste(readClipboardItems(e), plainText, isPoeItemText);
  if (result.kind === "images") {
    e.preventDefault();
    onAttachImageFiles(result.files);
    return;
  }
  if (result.kind === "poe_item_text") {
    e.preventDefault();
    onAttachPastedItemText(result.text);
  }
}

function DragHereBanner({ isDragOver, t }: { isDragOver: boolean; t: TranslateFn }) {
  if (!isDragOver) return null;
  return (
    <div className="mb-2 rounded border border-[#dfba78]/40 bg-[#23150b] px-2.5 py-1.5 text-center text-xs font-medium text-[#f3dca4]">
      {t("chat.drop_here")}
    </div>
  );
}

function ComposerToolbarHeader({
  loadedBuild,
  undoingLocal,
  isStreaming,
  settingsOpen,
  onOpenItemModal,
  onUndoLocalChanges,
  onPrefillInput,
  onOpenUsageSettings,
}: {
  loadedBuild: MobalyticsBuild | null;
  undoingLocal: boolean;
  isStreaming: boolean;
  settingsOpen: boolean;
  onOpenItemModal: () => void;
  onUndoLocalChanges: () => void;
  onPrefillInput: (text: string) => void;
  onOpenUsageSettings: () => void;
}) {
  const localChangesCount = loadedBuild?.local_changes?.length ?? 0;
  return (
    <ChatToolbar
      hasBuild={Boolean(loadedBuild)}
      localChanges={localChangesCount}
      undoing={undoingLocal}
      onCompareItem={onOpenItemModal}
      onUndo={onUndoLocalChanges}
      onPrefill={onPrefillInput}
    >
      <CliQuotaAlert busy={isStreaming || settingsOpen} onOpen={onOpenUsageSettings} />
    </ChatToolbar>
  );
}

interface ComposerBoxProps {
  composer: ChatInterfaceComposerProps;
  input: string;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  onInputChange: (value: string) => void;
  onKeyDown: (e: KeyboardEvent<HTMLTextAreaElement>) => void;
  onPaste: (e: ClipboardEvent<HTMLTextAreaElement>) => void;
  onSend: () => void;
}

function ComposerBox({
  composer,
  input,
  textareaRef,
  onInputChange,
  onKeyDown,
  onPaste,
  onSend,
}: ComposerBoxProps) {
  const canSend = hasComposerPayload(input, composer.attachedElements, composer.attachedImages);
  return (
    <div className={`rounded-lg border p-2 transition ${composerBoxClass(composer.isDragOver)}`}>
      <DragHereBanner isDragOver={composer.isDragOver} t={composer.t} />
      <AttachedElementsList
        attachedElements={composer.attachedElements}
        onRemovePastedElement={composer.onRemovePastedElement}
        onRemoveBuildElement={composer.onRemoveBuildElement}
        shownSubtitle={composer.shownSubtitle}
        locName={composer.locName}
        locStat={composer.locStat}
        t={composer.t}
      />
      <AttachedImagesStrip
        attachedImages={composer.attachedImages}
        onOpenLightbox={composer.onOpenLightbox}
        onRemoveImage={composer.onRemoveImage}
        t={composer.t}
      />
      <ImageNoticeBanner
        imageNotice={composer.imageNotice}
        onDismiss={composer.onDismissImageNotice}
        t={composer.t}
      />
      <ComposerInputRow
        imageInputRef={composer.imageInputRef}
        textareaRef={textareaRef}
        attachedImageCount={composer.attachedImages.length}
        input={input}
        composerPlaceholder={composer.composerPlaceholder}
        isStreaming={composer.isStreaming}
        canSend={canSend}
        onOpenItemModal={composer.onOpenItemModal}
        onAttachImageFiles={composer.onAttachImageFiles}
        onInputChange={onInputChange}
        onKeyDown={onKeyDown}
        onPaste={onPaste}
        onStop={composer.onStop}
        onSend={onSend}
        t={composer.t}
      />
    </div>
  );
}

const ChatInterfaceComposer = React.memo(
  React.forwardRef<ComposerHandle, ChatInterfaceComposerProps>(
    function ChatInterfaceComposer(props, ref) {
      const {
        attachedElements,
        attachedImages,
        isStreaming,
        onAttachImageFiles,
        onAttachPastedItemText,
        onSend,
      } = props;
      const [input, setInput] = useState("");
      const textareaRef = useRef<HTMLTextAreaElement | null>(null);

      useTextareaAutosize(textareaRef, input, props.composerPlaceholder);

      useImperativeHandle(
        ref,
        () => ({
          focus: () => textareaRef.current?.focus(),
          insertText: (rawText: string) => setInput((prev) => appendComposerText(prev, rawText)),
          clearInput: () => setInput(""),
        }),
        []
      );

      const prefillInput = useCallback((text: string) => {
        setInput((prev) => prependComposerText(prev, text));
        textareaRef.current?.focus();
      }, []);

      const handleSend = useCallback(() => {
        if (isStreaming) return;
        const trimmed = resolveSendText(input, attachedElements, attachedImages);
        if (trimmed === null) return;
        setInput("");
        onSend(trimmed);
      }, [attachedElements, attachedImages, input, isStreaming, onSend]);

      const handleKeyDown = useCallback(
        (e: KeyboardEvent<HTMLTextAreaElement>) => {
          if (isEnterSendKey(e)) {
            e.preventDefault();
            handleSend();
          }
        },
        [handleSend]
      );

      const handleTextareaPaste = useCallback(
        (e: ClipboardEvent<HTMLTextAreaElement>) => {
          dispatchClipboardPaste(e, onAttachImageFiles, onAttachPastedItemText);
        },
        [onAttachImageFiles, onAttachPastedItemText]
      );

      const widthClass = props.buildStageOpen ? "" : "mx-auto max-w-3xl";

      return (
        <div className="p-3.5 pt-1">
          <div className={widthClass}>
            <ComposerToolbarHeader
              loadedBuild={props.loadedBuild}
              undoingLocal={props.undoingLocal}
              isStreaming={props.isStreaming}
              settingsOpen={props.settingsOpen}
              onOpenItemModal={props.onOpenItemModal}
              onUndoLocalChanges={props.onUndoLocalChanges}
              onPrefillInput={prefillInput}
              onOpenUsageSettings={props.onOpenUsageSettings}
            />
            <ComposerBox
              composer={props}
              input={input}
              textareaRef={textareaRef}
              onInputChange={setInput}
              onKeyDown={handleKeyDown}
              onPaste={handleTextareaPaste}
              onSend={handleSend}
            />
          </div>
        </div>
      );
    }
  )
);

ChatInterfaceComposer.displayName = "ChatInterfaceComposer";

export default ChatInterfaceComposer;
