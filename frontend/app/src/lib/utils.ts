import { clsx, type ClassValue } from "clsx"
import { extendTailwindMerge } from "tailwind-merge"

export const Z_LEVELS = ["raised", "sticky", "pinned", "overlay", "capture"] as const

// Custom `--text-*` tokens in tokens.css, which twMerge reads as a colour unless registered.
export const FONT_SIZE_TOKENS = [
  "2xs",
  "caption",
  "panel",
  "title",
  "dialog",
  "thread",
  "section",
  "hero",
  "report-title",
  "report-h1",
  "report-h2",
  "report-h3",
  "report",
  "report-caption",
] as const

// Custom shadows: `--shadow-*` tokens and the box-shadow `@utility` blocks in index.css.
export const SHADOW_TOKENS = [
  "pane",
  "pop",
  "composer",
  "header-rule",
  "tab-active",
  "tab-unseen",
  "capture-dim",
] as const

const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      z: [{ z: [...Z_LEVELS] }],
      "font-size": [{ text: [...FONT_SIZE_TOKENS] }],
      shadow: [{ shadow: [...SHADOW_TOKENS] }],
    },
  },
})

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}
