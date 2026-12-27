import { describe, expect, it } from "vitest"
import {
  clampChatShare,
  groupCap,
  measure,
  resolve,
  roomForGroup,
  type OpenPanels,
} from "./window-rule"

const ALL: OpenPanels = { view: true, inspector: true, chat: true }

const closed = (width: number, chatShare = 0.28, groups = 1, want = ALL) =>
  resolve({ width, chatShare, groups, want }).closedByWindow

describe("resolve", () => {
  it.each([
    [1438, []],
    [1437, ["view"]],
    [1173, ["view"]],
    [1172, ["view", "inspector"]],
    [864, ["view", "inspector"]],
    [863, ["view", "inspector", "chat"]],
  ])("closes view, inspector, chat in turn: %ipx", (width, expected) => {
    expect(closed(width)).toEqual(expected)
  })
})

describe("resolve with other shares, groups and wishes", () => {
  it("closes the view earlier for a wider chat", () => {
    expect(closed(1500)).toEqual([])
    expect(closed(1500, 0.4)).toEqual(["view"])
  })

  it("closes the chat for two groups where one keeps it", () => {
    expect(closed(1100)).not.toContain("chat")
    expect(closed(1100, 0.28, 2)).toContain("chat")
  })

  it("never lists a panel the user does not have open", () => {
    const want = { view: false, inspector: true, chat: false }
    expect(closed(700, 0.28, 1, want)).toEqual(["inspector"])
  })
})

describe("measure", () => {
  it("shares what the sidebar and the gaps leave", () => {
    // 1440 - 317 sidebar - 32 gaps = 1091, of which the chat takes 0.28.
    const { chat, group, content } = measure(1440, 0.28, 1, ALL)
    expect(chat).toBeCloseTo(305.48)
    expect(group).toBeCloseTo(785.52)
    expect(content).toBeCloseTo(481.52)
  })
})

describe("groupCap", () => {
  it.each([
    [500, 1],
    [1043, 1],
    [1044, 2],
    [1531, 2],
    [1532, 3],
    [3000, 3],
  ])("at %ipx", (width, cap) => {
    expect(groupCap(width)).toBe(cap)
  })
})

describe("clampChatShare", () => {
  const chatOnly = { view: false, inspector: false, chat: true }

  it("lowers a share that would close the chat to the widest that keeps it", () => {
    // 900px leaves 816 for chat and content, so the chat may take 336 of it.
    const share = clampChatShare(0.45, 900, 1)!
    expect(share).toBeCloseTo(336 / 816)
    expect(closed(900, share, 1, chatOnly)).toEqual([])
  })

  it("leaves a fitting share alone", () => {
    expect(clampChatShare(0.28, 1440, 1)).toBe(0.28)
    // Above chatMax, which already bounds the column.
    expect(clampChatShare(0.6, 1000, 1)).toBe(0.6)
  })

  it("returns null when even the narrowest chat does not fit", () => {
    expect(clampChatShare(0.28, 800, 1)).toBeNull()
  })
})

describe("roomForGroup", () => {
  it.each([
    [1440, true],
    [1200, false],
  ])("has room for a second group at the default chat share: %ipx %s", (width, expected) => {
    expect(roomForGroup({ width, chatShare: 0.28, groups: 1, chat: true })).toBe(expected)
  })

  it("counts a hidden chat as taking no width", () => {
    expect(roomForGroup({ width: 1200, chatShare: 0.28, groups: 1, chat: false })).toBe(true)
  })
})
