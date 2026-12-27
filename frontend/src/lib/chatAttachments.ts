export type ImageNoticeSpec =
  | { kind: "none" }
  | { kind: "max"; max: number }
  | { kind: "truncated"; count: number; max: number };

export interface ImageQuotaPlan<T> {
  accepted: T[];
  notice: ImageNoticeSpec;
}

export type ImageDataUrlValidation =
  | { ok: true; dataUrl: string }
  | { ok: false; reason: "invalid" | "too_large" };

export function planImageBatch<T extends { type: string }>(
  files: readonly T[],
  existingCount: number,
  maxImages: number
): ImageQuotaPlan<T> | null {
  const validFiles = files.filter((f) => f.type.startsWith("image/"));
  if (validFiles.length === 0) return null;
  const availableSlots = Math.max(0, maxImages - existingCount);
  if (availableSlots === 0) {
    return { accepted: [], notice: { kind: "max", max: maxImages } };
  }
  if (validFiles.length > availableSlots) {
    return {
      accepted: validFiles.slice(0, availableSlots),
      notice: { kind: "truncated", count: availableSlots, max: maxImages },
    };
  }
  return {
    accepted: validFiles.slice(0, availableSlots),
    notice: { kind: "none" },
  };
}

export function validateImageDataUrl(
  raw: unknown,
  maxChars: number
): ImageDataUrlValidation {
  if (typeof raw !== "string" || !raw.startsWith("data:image/")) {
    return { ok: false, reason: "invalid" };
  }
  if (raw.length > maxChars) {
    return { ok: false, reason: "too_large" };
  }
  return { ok: true, dataUrl: raw };
}

export function appendImageWithinCap(
  prev: readonly string[],
  dataUrl: string,
  maxImages: number
): readonly string[] {
  return prev.length < maxImages ? [...prev, dataUrl] : prev;
}
