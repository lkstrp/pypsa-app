/** Screenshot intake for the feedback dialog: decode, downscale, re-encode, size-check. */

export const MAX_IMAGES = 3
export const MAX_IMAGE_BYTES = 2 * 1024 * 1024
/** Decoded total across all images: base64 grows it by 4/3, which keeps the body
 * with comment, diagnostics and snapshot under the console's 8 MiB cap. */
export const MAX_TOTAL_IMAGE_BYTES = 5 * 1024 * 1024
export const MAX_IMAGE_WIDTH = 2000
const JPEG_QUALITY = 0.85

export interface FeedbackImage {
  name: string
  media_type: "image/png" | "image/jpeg"
  /** Base64 without the `data:` prefix. */
  data: string
  /** A data URL for the thumbnail. */
  preview: string
}

/** Thrown for an image the dialog refuses; the message is shown as is. */
export class ImageRefused extends Error {}

/** Bytes the base64 `data` decodes to. */
export function decodedBytes(base64: string): number {
  const padding = base64.endsWith("==") ? 2 : base64.endsWith("=") ? 1 : 0
  return Math.floor((base64.length * 3) / 4) - padding
}

/** Decodes `file`, scales it to at most `MAX_IMAGE_WIDTH` wide, and re-encodes it: PNG stays PNG, anything else becomes JPEG. */
export async function prepareImage(file: File): Promise<FeedbackImage> {
  if (!file.type.startsWith("image/")) throw new ImageRefused(`${file.name} is not an image.`)
  let bitmap: ImageBitmap
  try {
    bitmap = await createImageBitmap(file)
  } catch {
    throw new ImageRefused(`${file.name} could not be read as an image.`)
  }
  try {
    const scale = Math.min(1, MAX_IMAGE_WIDTH / bitmap.width)
    const canvas = document.createElement("canvas")
    canvas.width = Math.round(bitmap.width * scale)
    canvas.height = Math.round(bitmap.height * scale)
    const ctx = canvas.getContext("2d")
    if (!ctx) throw new ImageRefused(`${file.name} could not be processed.`)
    const media_type = file.type === "image/png" ? "image/png" : "image/jpeg"
    if (media_type === "image/jpeg") {
      // JPEG has no alpha, which would turn transparent areas black.
      ctx.fillStyle = "#fff"
      ctx.fillRect(0, 0, canvas.width, canvas.height)
    }
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
    const preview =
      media_type === "image/png"
        ? canvas.toDataURL("image/png")
        : canvas.toDataURL("image/jpeg", JPEG_QUALITY)
    const data = preview.slice(preview.indexOf(",") + 1)
    if (decodedBytes(data) > MAX_IMAGE_BYTES) {
      throw new ImageRefused(`${file.name} is over 2 MB after downscaling.`)
    }
    return { name: file.name, media_type, data, preview }
  } finally {
    bitmap.close()
  }
}

/** The shortcut that takes a screenshot on this platform. */
export function screenshotShortcut(platform: string = navigator.platform): string {
  if (/mac|iphone|ipad/i.test(platform)) return "⌘⇧4 or ⌘⇧5"
  if (/win/i.test(platform)) return "Win+Shift+S"
  return "PrtSc"
}
