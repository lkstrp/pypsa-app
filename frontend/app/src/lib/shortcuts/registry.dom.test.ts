import { afterEach, describe, expect, it } from "vitest"
import { isMac } from "@/lib/keys"
import {
  DEFS,
  RESERVED,
  UNBOUND,
  SHORTCUT_IDS,
  bindingOf,
  conflictFor,
  contextOf,
  formatBinding,
  isValidBinding,
  matches,
  type ShortcutId,
} from "./registry"

afterEach(() => {
  document.body.innerHTML = ""
})

function key(init: KeyboardEventInit): KeyboardEvent {
  return new KeyboardEvent("keydown", init)
}

describe("contextOf", () => {
  it("is composer inside the prompt input form", () => {
    document.body.innerHTML = `<form data-slot="ai-prompt-input"><textarea id="t"></textarea></form>`
    expect(contextOf(document.getElementById("t"))).toBe("composer")
  })

  it("is field for another input, select and contenteditable", () => {
    document.body.innerHTML = `<input id="i"><select id="s"></select><div id="c" contenteditable="true"></div>`
    expect(contextOf(document.getElementById("i"))).toBe("field")
    expect(contextOf(document.getElementById("s"))).toBe("field")
    const c = document.getElementById("c") as HTMLElement
    expect(contextOf(c)).toBe("field")
  })

  it("is outside for the body, a button and null", () => {
    document.body.innerHTML = `<button id="b"></button>`
    expect(contextOf(document.body)).toBe("outside")
    expect(contextOf(document.getElementById("b"))).toBe("outside")
    expect(contextOf(null)).toBe("outside")
  })
})

describe("bindingOf and matches", () => {
  it("reads letters from code so Option+W matches on Mac", () => {
    const e = key({ key: "∑", code: "KeyW", altKey: true })
    expect(bindingOf(e)).toBe("Alt+W")
    expect(matches("Alt+W", e)).toBe(true)
  })

  it("reads a printed letter from key so Mod+Z follows QWERTZ and AZERTY layouts", () => {
    expect(bindingOf(key({ key: "z", code: "KeyY", ctrlKey: true }))).toBe("Mod+Z")
    expect(bindingOf(key({ key: "z", code: "KeyW", ctrlKey: true }))).toBe("Mod+Z")
    expect(bindingOf(key({ key: "w", code: "KeyZ", altKey: true }))).toBe("Alt+W")
  })

  it("reads a shifted symbol from key so / and Mod+/ fire on QWERTZ and AZERTY", () => {
    const qwertz = { key: "/", code: "Digit7", shiftKey: true }
    const azerty = { key: "/", code: "Period", shiftKey: true }
    for (const e of [qwertz, azerty]) {
      expect(bindingOf(key(e))).toBe("/")
      expect(matches("/", key(e))).toBe(true)
      expect(matches("Mod+/", key({ ...e, ctrlKey: true }))).toBe(true)
    }
  })

  it("reads a shifted non-Latin letter from code so Mod+Shift+Z fires on Cyrillic and Greek", () => {
    for (const k of ["Я", "Ζ"]) {
      const e = key({ key: k, code: "KeyZ", ctrlKey: true, shiftKey: true })
      expect(bindingOf(e)).toBe("Mod+Shift+Z")
      expect(matches("Mod+Shift+Z", e)).toBe(true)
    }
  })

  it("keeps an unshifted digit key as its digit so Mod+1 follows AZERTY", () => {
    expect(bindingOf(key({ key: "&", code: "Digit1", ctrlKey: true }))).toBe("Mod+1")
  })

  it("keeps Shift+Escape apart from Escape", () => {
    const shifted = key({ key: "Escape", code: "Escape", shiftKey: true })
    const plain = key({ key: "Escape", code: "Escape" })
    expect(matches("Shift+Escape", shifted)).toBe(true)
    expect(matches("Escape", shifted)).toBe(false)
    expect(matches("Escape", plain)).toBe(true)
    expect(matches("Shift+Escape", plain)).toBe(false)
  })

  it("matches / only without modifiers", () => {
    expect(matches("/", key({ key: "/", code: "Slash" }))).toBe(true)
    expect(matches("/", key({ key: "/", code: "Slash", ctrlKey: true }))).toBe(false)
    expect(matches("Mod+/", key({ key: "/", code: "Slash", ctrlKey: true }))).toBe(true)
    expect(matches("Mod+/", key({ key: "/", code: "Slash" }))).toBe(false)
  })

  it("resolves Mod to ctrl in jsdom", () => {
    const e = key({ key: "k", code: "KeyK", ctrlKey: true })
    expect(bindingOf(e)).toBe("Mod+K")
    expect(matches("Mod+K", e)).toBe(true)
    expect(matches("Mod+K", key({ key: "k", code: "KeyK", metaKey: true }))).toBe(false)
  })

  it("orders modifiers and names arrows", () => {
    const e = key({ key: "ArrowLeft", code: "ArrowLeft", ctrlKey: true, altKey: true })
    expect(bindingOf(e)).toBe("Mod+Alt+ArrowLeft")
    expect(bindingOf(key({ key: "Z", code: "KeyZ", ctrlKey: true, shiftKey: true }))).toBe(
      "Mod+Shift+Z",
    )
  })
})

describe("formatBinding", () => {
  it("uses glyphs on Mac", () => {
    expect(formatBinding("Mod+Shift+O", true)).toBe("⇧⌘O")
    expect(formatBinding("Mod+Alt+ArrowLeft", true)).toBe("⌥⌘←")
    expect(formatBinding("Alt+W", true)).toBe("⌥W")
  })

  it("spells modifiers out elsewhere", () => {
    expect(formatBinding("Mod+Shift+O", false)).toBe("Ctrl+Shift+O")
    expect(formatBinding("Mod+Alt+ArrowLeft", false)).toBe("Ctrl+Alt+←")
    expect(formatBinding("/", false)).toBe("/")
  })
})

describe("isValidBinding", () => {
  it("rejects a lone modifier and accepts a key", () => {
    expect(isValidBinding("Mod")).toBe(false)
    expect(isValidBinding("Shift")).toBe(false)
    expect(isValidBinding("Mod+Shift")).toBe(false)
    expect(isValidBinding("Mod+K")).toBe(true)
    expect(isValidBinding("/")).toBe(true)
  })
})

describe("the default set", () => {
  const defaults = Object.fromEntries(SHORTCUT_IDS.map((id) => [id, DEFS[id].binding])) as Record<
    ShortcutId,
    string
  >

  it("has no conflicts", () => {
    for (const id of SHORTCUT_IDS) expect(conflictFor(defaults, id, defaults[id])).toBeUndefined()
  })

  it("opens a new group on a German Windows and a Mac press, but not on AltGr+G", () => {
    const binding = DEFS["group.new"].binding
    expect(matches(binding, key({ key: "g", code: "KeyG", altKey: true }))).toBe(true)
    expect(matches(binding, key({ key: "©", code: "KeyG", altKey: true }))).toBe(true)
    expect(matches(binding, key({ key: "g", code: "KeyG", ctrlKey: true, altKey: true }))).toBe(
      false,
    )
  })

  it("uses no reserved binding", () => {
    for (const id of SHORTCUT_IDS) expect(RESERVED.has(DEFS[id].binding)).toBe(false)
  })

  it("lists the reserved combinations", () => {
    for (const b of [
      "Mod+W",
      "Mod+T",
      "Mod+Tab",
      "Mod+Shift+Tab",
      "Ctrl+Tab",
      "Ctrl+Shift+Tab",
      "Mod+1",
      "Mod+9",
      "F5",
      "F11",
    ])
      expect(RESERVED.has(b)).toBe(true)
  })

  it("reserves the tab-switching PageUp and PageDown combinations off Mac", () => {
    for (const b of ["Mod+PageUp", "Mod+PageDown"]) expect(RESERVED.has(b)).toBe(!isMac)
  })
})

describe("an unbound shortcut", () => {
  it("matches no key, shows nothing and never conflicts", () => {
    const e = new KeyboardEvent("keydown", { key: "a" })
    expect(matches(UNBOUND, e)).toBe(false)
    expect(formatBinding(UNBOUND)).toBe("")
    const defaults = Object.fromEntries(SHORTCUT_IDS.map((id) => [id, DEFS[id].binding])) as Record<
      ShortcutId,
      string
    >
    const unbound = { ...defaults, "chat.toggle": UNBOUND, "inspector.toggle": UNBOUND }
    expect(conflictFor(unbound, "chat.toggle", UNBOUND)).toBeUndefined()
  })
})

describe("conflictFor", () => {
  const defaults = Object.fromEntries(SHORTCUT_IDS.map((id) => [id, DEFS[id].binding])) as Record<
    ShortcutId,
    string
  >

  it("names the other shortcut a binding would collide with", () => {
    expect(conflictFor(defaults, "tab.close", "Mod+J")).toBe("chat.toggle")
  })

  it("ignores the shortcut itself and an unbound one", () => {
    expect(conflictFor(defaults, "chat.toggle", "Mod+J")).toBeUndefined()
    expect(conflictFor(defaults, "group.new", "Mod+K")).toBe("palette.open")
    expect(
      conflictFor({ ...defaults, "chat.toggle": UNBOUND }, "tab.close", "Mod+J"),
    ).toBeUndefined()
  })
})
