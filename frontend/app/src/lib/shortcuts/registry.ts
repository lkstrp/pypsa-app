/** The shell's shortcut ids, default bindings and focus contexts, pure so every reader shares them. */
import { isMac } from "@/lib/keys"

export const SHORTCUT_IDS = [
  "palette.open",
  "agent.stop",
  "shortcuts.list",
  "page.print",
  "chat.new",
  "composer.focus",
  "composer.focusSlash",
  "group.new",
  "tab.close",
  "tab.prev",
  "tab.next",
  "layout.undo",
  "layout.redo",
  "chat.toggle",
  "inspector.toggle",
] as const

export type ShortcutId = (typeof SHORTCUT_IDS)[number]

/** Where the focus sits: no text field, the chat composer, or any other text field. */
export type FocusContext = "outside" | "composer" | "field"

type ShortcutGroup = "General" | "Agent and chat" | "Tabs and groups" | "Layout"

export interface ShortcutDef {
  label: string
  group: ShortcutGroup
  /** Normalised like `Mod+Shift+O`, where `Mod` is ⌘ on Mac and Ctrl elsewhere. */
  binding: string
  contexts: readonly FocusContext[]
  /** Fires again while the key is held. */
  repeatable?: boolean
}

const GLOBAL = ["outside", "composer", "field"] as const
const OUTSIDE = ["outside"] as const
const OUTSIDE_OR_COMPOSER = ["outside", "composer"] as const

/** Keyed by id, so an id without a definition fails to compile. */
export const DEFS: Record<ShortcutId, ShortcutDef> = {
  "palette.open": {
    label: "Command palette and search",
    group: "General",
    binding: "Mod+K",
    contexts: OUTSIDE_OR_COMPOSER,
  },
  "agent.stop": {
    label: "Stop the agent",
    group: "Agent and chat",
    binding: "Escape",
    contexts: OUTSIDE_OR_COMPOSER,
  },
  "shortcuts.list": {
    label: "Keyboard shortcuts",
    group: "General",
    binding: "Mod+/",
    contexts: GLOBAL,
  },
  "page.print": {
    label: "Print the report or board",
    group: "General",
    binding: "Mod+P",
    contexts: GLOBAL,
  },
  "chat.new": {
    label: "New chat",
    group: "Agent and chat",
    binding: "Mod+Shift+O",
    contexts: GLOBAL,
  },
  "composer.focus": {
    label: "Focus the composer",
    group: "Agent and chat",
    binding: "Shift+Escape",
    contexts: GLOBAL,
  },
  "composer.focusSlash": {
    label: "Focus the composer (quick)",
    group: "Agent and chat",
    binding: "/",
    contexts: OUTSIDE,
  },
  "group.new": {
    label: "Open tab in a new group",
    group: "Tabs and groups",
    binding: "Mod+\\",
    contexts: OUTSIDE,
  },
  "tab.close": {
    label: "Close tab",
    group: "Tabs and groups",
    binding: "Alt+W",
    contexts: OUTSIDE,
  },
  "tab.prev": {
    label: "Previous tab",
    group: "Tabs and groups",
    binding: "Mod+Alt+ArrowLeft",
    contexts: GLOBAL,
    repeatable: true,
  },
  "tab.next": {
    label: "Next tab",
    group: "Tabs and groups",
    binding: "Mod+Alt+ArrowRight",
    contexts: GLOBAL,
    repeatable: true,
  },
  "layout.undo": {
    label: "Undo layout change",
    group: "Layout",
    binding: "Mod+Z",
    contexts: OUTSIDE,
  },
  "layout.redo": {
    label: "Redo layout change",
    group: "Layout",
    binding: "Mod+Shift+Z",
    contexts: OUTSIDE,
  },
  "chat.toggle": {
    label: "Toggle chat",
    group: "Layout",
    binding: "Mod+J",
    contexts: GLOBAL,
  },
  "inspector.toggle": {
    label: "Toggle inspector",
    group: "Layout",
    binding: "Mod+I",
    contexts: OUTSIDE_OR_COMPOSER,
  },
}

/** Which focus context a keydown's target is in. */
export function contextOf(target: EventTarget | null): FocusContext {
  const el = target as HTMLElement | null
  if (!el || typeof el.closest !== "function") return "outside"
  if (el.closest('[data-slot="ai-prompt-input"]') && isTextual(el)) return "composer"
  return isTextual(el) ? "field" : "outside"
}

function isTextual(el: HTMLElement): boolean {
  return (
    el.isContentEditable ||
    !!el.closest('[contenteditable=""],[contenteditable="true"]') ||
    ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)
  )
}

const MODIFIER_ORDER = ["Mod", "Ctrl", "Meta", "Alt", "Shift"] as const
export const MODIFIER_KEYS: ReadonlySet<string> = new Set([
  "Control",
  "Meta",
  "Alt",
  "Shift",
  "AltGraph",
  "OS",
])

interface Parsed {
  mods: Set<string>
  key: string
}

function parse(binding: string): Parsed {
  const mods = new Set<string>()
  let rest = binding
  for (;;) {
    const mod = MODIFIER_ORDER.find((m) => rest.startsWith(`${m}+`) && rest.length > m.length + 1)
    if (!mod) break
    mods.add(mod)
    rest = rest.slice(mod.length + 1)
  }
  return { mods, key: rest }
}

function join({ mods, key }: Parsed): string {
  return [...MODIFIER_ORDER.filter((m) => mods.has(m)), key].join("+")
}

// A symbol typed with Shift, such as / on QWERTZ (Shift+7) or AZERTY (Shift+:), names itself and the Shift was only needed to type it.
// A letter or digit in any script is no symbol, so Shift+Я keeps its Shift and falls through to code.
function shiftedSymbol(e: KeyboardEvent): boolean {
  return e.shiftKey && !e.altKey && e.key.length === 1 && !/^[\p{L}\p{N} ]$/u.test(e.key)
}

// The printed letter wins so ⌘Z follows QWERTZ and AZERTY; code covers Mac Option symbols and non-Latin layouts.
function keyName(e: KeyboardEvent): string {
  if (/^[a-z]$/i.test(e.key)) return e.key.toUpperCase()
  if (shiftedSymbol(e)) return e.key
  const code = e.code ?? ""
  if (/^Key[A-Z]$/.test(code)) return code.slice(3)
  if (/^Digit\d$/.test(code)) return code.slice(5)
  if (e.key === " ") return "Space"
  return e.key.length === 1 ? e.key.toUpperCase() : e.key
}

/** The normalised binding a keydown produces, with Mod resolved for the platform. */
export function bindingOf(e: KeyboardEvent): string {
  const mods = new Set<string>()
  if (isMac ? e.metaKey : e.ctrlKey) mods.add("Mod")
  if (isMac && e.ctrlKey) mods.add("Ctrl")
  if (!isMac && e.metaKey) mods.add("Meta")
  if (e.altKey) mods.add("Alt")
  if (e.shiftKey && !shiftedSymbol(e)) mods.add("Shift")
  return join({ mods, key: keyName(e) })
}

/** The binding of a shortcut the user took the key from: it fires on nothing. */
export const UNBOUND = ""

/** Whether a keydown is exactly this binding. */
export function matches(binding: string, e: KeyboardEvent): boolean {
  if (binding === UNBOUND || MODIFIER_KEYS.has(e.key)) return false
  return normalize(binding) === bindingOf(e)
}

function normalize(binding: string): string {
  const { mods, key } = parse(binding)
  return join({ mods, key: key.length === 1 ? key.toUpperCase() : key })
}

/** A binding needs a key besides its modifiers. */
export function isValidBinding(binding: string): boolean {
  const { key } = parse(binding)
  return key !== "" && !MODIFIER_ORDER.some((m) => m === key) && !MODIFIER_KEYS.has(key)
}

const KEY_GLYPHS: Record<string, string> = {
  ArrowLeft: "←",
  ArrowRight: "→",
  ArrowUp: "↑",
  ArrowDown: "↓",
  Escape: "Esc",
  Space: "Space",
}

/** A binding as the user reads it: glyphs on Mac, spelled-out modifiers elsewhere. */
export function formatBinding(binding: string, mac: boolean = isMac): string {
  if (binding === UNBOUND) return ""
  const { mods, key } = parse(binding)
  const shown = KEY_GLYPHS[key] ?? key
  if (mac) {
    const glyphs: [string, string][] = [
      ["Ctrl", "⌃"],
      ["Alt", "⌥"],
      ["Shift", "⇧"],
      ["Mod", "⌘"],
      ["Meta", "⌘"],
    ]
    return (
      glyphs
        .filter(([m]) => mods.has(m))
        .map(([, g]) => g)
        .join("") + shown
    )
  }
  const names: [string, string][] = [
    ["Mod", "Ctrl"],
    ["Ctrl", "Ctrl"],
    ["Meta", "Win"],
    ["Alt", "Alt"],
    ["Shift", "Shift"],
  ]
  const seen = new Set<string>()
  const parts = names
    .filter(([m]) => mods.has(m))
    .map(([, n]) => n)
    .filter((n) => !seen.has(n) && !!seen.add(n))
  return [...parts, shown].join("+")
}

/** Browser and OS combinations that rebinding refuses. */
export const RESERVED: ReadonlySet<string> = new Set([
  "Mod+W",
  "Mod+T",
  "Mod+N",
  "Mod+Shift+N",
  "Mod+Shift+T",
  "Mod+Shift+W",
  "Mod+Q",
  "Mod+L",
  "Mod+R",
  "Mod+Tab",
  "Mod+Shift+Tab",
  "Ctrl+Tab",
  "Ctrl+Shift+Tab",
  "F5",
  "F11",
  ...Array.from({ length: 9 }, (_, i) => `Mod+${i + 1}`),
  ...(isMac ? ["Mod+H", "Mod+M"] : ["Mod+PageUp", "Mod+PageDown"]),
])

/** The other shortcut `binding` would collide with if `id` took it, if any. */
export function conflictFor(
  bindings: Record<ShortcutId, string>,
  id: ShortcutId,
  binding: string,
): ShortcutId | undefined {
  const wanted = normalize(binding)
  return SHORTCUT_IDS.find(
    (other) => other !== id && bindings[other] !== UNBOUND && normalize(bindings[other]) === wanted,
  )
}
