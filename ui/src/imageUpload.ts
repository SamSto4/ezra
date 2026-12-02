// Gets a picture ready to send with a request: checks its type, shrinks it in the browser so
// the long side is at most 1568 px (the size the model reads best), and rejects anything still
// over 5 MB. GIFs are sent as they are, so animations aren't lost.

import type { AskImage } from "./api";

export const MAX_IMAGES = 4;
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
const MAX_SIDE = 1568;
const TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"] as const;

export interface PreparedImage extends AskImage {
  key: string;
  name: string;
  url: string; // data: URL for the thumbnail
  bytes: number;
}

const mb = (n: number) => `${(n / 1024 / 1024).toFixed(1)} MB`;

function readDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = () => reject(new Error("Couldn't read that file."));
    r.readAsDataURL(blob);
  });
}

function loadImage(blob: Blob): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("That picture couldn't be opened.")); };
    img.src = url;
  });
}

function toBlob(canvas: HTMLCanvasElement, type: string, quality?: number): Promise<Blob> {
  return new Promise((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("Couldn't shrink that picture."))), type, quality));
}

/** Throws an Error with a friendly message when the file can't be used. */
export async function prepareImage(file: File): Promise<PreparedImage> {
  const type = file.type as AskImage["media_type"];
  const name = file.name || "Pasted image";
  if (!TYPES.includes(type)) throw new Error(`${name} isn't a PNG, JPEG, WebP or GIF picture.`);

  let blob: Blob = file;
  let mediaType: AskImage["media_type"] = type;
  if (type !== "image/gif") {
    const img = await loadImage(file);
    const w = img.naturalWidth, h = img.naturalHeight;
    const scale = Math.min(1, MAX_SIDE / Math.max(w, h, 1));
    // Re-encode when it's too big to send as is, or too large on the long side.
    if (scale < 1 || file.size > MAX_IMAGE_BYTES) {
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(w * scale));
      canvas.height = Math.max(1, Math.round(h * scale));
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("Couldn't shrink that picture.");
      const keepPng = type === "image/png";
      if (!keepPng) { ctx.fillStyle = "#ffffff"; ctx.fillRect(0, 0, canvas.width, canvas.height); }
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      blob = await toBlob(canvas, keepPng ? "image/png" : "image/jpeg", keepPng ? undefined : 0.9);
      mediaType = keepPng ? "image/png" : "image/jpeg";
    }
  }
  if (blob.size > MAX_IMAGE_BYTES) {
    throw new Error(`${name} is ${mb(blob.size)} even after shrinking it. Pictures need to be under 5 MB.`);
  }
  const url = await readDataUrl(blob);
  const base64 = url.slice(url.indexOf(",") + 1);
  return { key: `${Date.now()}-${Math.random().toString(36).slice(2)}`, name, url: `data:${mediaType};base64,${base64}`,
           base64, media_type: mediaType, bytes: blob.size };
}

/** Image files from a paste or a drop. */
export function imageFiles(list: DataTransferItemList | FileList | null | undefined): File[] {
  if (!list) return [];
  const out: File[] = [];
  for (const item of Array.from(list as ArrayLike<DataTransferItem | File>)) {
    if (item instanceof File) { if (item.type.startsWith("image/")) out.push(item); continue; }
    if (item.kind === "file" && item.type.startsWith("image/")) {
      const f = item.getAsFile();
      if (f) out.push(f);
    }
  }
  return out;
}
