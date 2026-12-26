/** What a window of a given width lets stay open around the tab content. */
import { MIN_CONTENT_PX, SHELL } from "@/lib/shell-dimensions"

export type Panel = "view" | "inspector" | "chat"
export type OpenPanels = Record<Panel, boolean>

const CLOSING_ORDER: Panel[] = ["view", "inspector", "chat"]

export function measure(width: number, chatShare: number, groups: number, open: OpenPanels) {
  const { rail, view, viewSeparator, inspector, gap, chatMin, chatMax } = SHELL
  const sidebar = rail + (open.view ? viewSeparator + view : 0)
  const space = width - sidebar - gap * (open.chat ? 4 : 3)
  const chat = open.chat ? Math.max(chatMin, Math.min(chatShare * space, chatMax * space)) : 0
  const group = (space - chat - gap * (groups - 1)) / groups
  return { chat, group, content: group - (open.inspector ? inspector : 0) }
}

/** Whether one more group fits beside `groups`, with the view and inspector closed and the chat as it is. */
export function roomForGroup({
  width,
  chatShare,
  groups,
  chat,
}: {
  width: number
  chatShare: number
  groups: number
  chat: boolean
}): boolean {
  const open = { view: false, inspector: false, chat }
  return measure(width, chatShare, groups + 1, open).content >= MIN_CONTENT_PX
}

export function resolve({
  width,
  chatShare,
  groups,
  want,
}: {
  width: number
  chatShare: number
  groups: number
  want: OpenPanels
}): { open: OpenPanels; closedByWindow: Panel[] } {
  const open = { ...want }
  const closedByWindow: Panel[] = []
  for (const panel of CLOSING_ORDER) {
    if (measure(width, chatShare, groups, open).content >= MIN_CONTENT_PX) break
    if (!open[panel]) continue
    open[panel] = false
    closedByWindow.push(panel)
  }
  return { open, closedByWindow }
}

/** The groups that fit with the view, the inspector and the chat all closed. */
export function groupCap(width: number): 1 | 2 | 3 {
  const { rail, gap } = SHELL
  const fit = Math.floor((width - rail - 3 * gap + gap) / (MIN_CONTENT_PX + gap))
  return fit >= 3 ? 3 : fit === 2 ? 2 : 1
}

/** The share, lowered to the widest that keeps the chat open once the view and inspector are closed. */
export function clampChatShare(share: number, width: number, groups: number): number | null {
  const open = { view: false, inspector: false, chat: true }
  const { chat, content } = measure(width, share, groups, open)
  if (content >= MIN_CONTENT_PX) return share
  const room = chat - (MIN_CONTENT_PX - content) * groups
  if (room < SHELL.chatMin) return null
  const space = width - SHELL.rail - SHELL.gap * 4
  // Rounded down, so float error never leaves the content a hair short.
  return Math.floor((room / space) * 1e6) / 1e6
}
