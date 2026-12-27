export interface DropDataLike<TFile extends { type: string }> {
  dragPayload: string;
  files: readonly TFile[];
}

export type DropClassification<TElement, TFile> =
  | { kind: "element"; element: TElement }
  | { kind: "malformed_element"; error: unknown }
  | { kind: "images"; files: TFile[] }
  | { kind: "ignore" };

export interface ClipboardItemLike<TFile> {
  kind: string;
  type: string;
  getAsFile: () => TFile | null;
}

export type PasteClassification<TFile> =
  | { kind: "images"; files: TFile[] }
  | { kind: "poe_item_text"; text: string }
  | { kind: "default" };

export function canAcceptDragTypes(
  types: readonly string[],
  dragMime: string
): boolean {
  return types.includes(dragMime) || types.includes("Files");
}

export function classifyDropPayload<TElement, TFile extends { type: string }>(
  payload: DropDataLike<TFile>
): DropClassification<TElement, TFile> {
  if (payload.dragPayload) {
    try {
      const element: TElement = JSON.parse(payload.dragPayload);
      return { kind: "element", element };
    } catch (error) {
      return { kind: "malformed_element", error };
    }
  }
  const files = payload.files.filter((f) => f.type.startsWith("image/"));
  return files.length > 0 ? { kind: "images", files } : { kind: "ignore" };
}

function extractClipboardImage<TFile>(
  item: ClipboardItemLike<TFile>
): TFile | null {
  if (item.kind === "file" && item.type.startsWith("image/")) {
    return item.getAsFile();
  }
  return null;
}

function collectClipboardImages<TFile>(
  items: readonly ClipboardItemLike<TFile>[] | null | undefined
): TFile[] {
  if (!items) return [];
  const files: TFile[] = [];
  for (const item of items) {
    const file = extractClipboardImage(item);
    if (file !== null) files.push(file);
  }
  return files;
}

export function classifyClipboardPaste<TFile>(
  items: readonly ClipboardItemLike<TFile>[] | null | undefined,
  plainText: string,
  isPoeItem: (text: string) => boolean
): PasteClassification<TFile> {
  const files = collectClipboardImages(items);
  if (files.length > 0) return { kind: "images", files };
  if (isPoeItem(plainText)) return { kind: "poe_item_text", text: plainText };
  return { kind: "default" };
}
