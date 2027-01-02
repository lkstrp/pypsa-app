/** Browser storage kept per user: the key suffix, the bind, and what an unbound document may do. */
import { afterEach, describe, expect, it, vi } from "vitest"
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord } from "./persisted"
import {
  bindUser,
  persistedPerUser,
  readUserJson,
  readUserString,
  rehydrateOnBind,
  resetUserStorage,
  writeUserJson,
  writeUserString,
} from "./user-storage"

interface Count {
  count: number
  label: string
}

function countStore(key: string) {
  const store = create<Count>()(
    persist(
      () => ({ count: 0, label: "live" }),
      persistedPerUser<Count, { count: number }>(
        key,
        (raw) => ({ count: isRecord(raw) && typeof raw.count === "number" ? raw.count : 0 }),
        (s) => ({ count: s.count }),
      ),
    ),
  )
  rehydrateOnBind(store)
  return store
}

const blob = (count: number) => JSON.stringify({ state: { count }, version: 0 })
const isNumber = (v: unknown): v is number => typeof v === "number"

afterEach(() => vi.restoreAllMocks())

describe("user strings and JSON", () => {
  it("gives each user only their own value of a key", () => {
    bindUser("u1")
    writeUserString("k", "one")
    writeUserJson("n", 1)
    resetUserStorage()
    bindUser("u2")
    expect(readUserString("k")).toBeNull()
    expect(readUserJson("n", isNumber)).toBeNull()
    writeUserString("k", "two")
    resetUserStorage()
    bindUser("u1")
    expect(readUserString("k")).toBe("one")
    expect(readUserJson("n", isNumber)).toBe(1)
    expect(localStorage.getItem("k:u2")).toBe("two")
  })

  it("reads null and stores nothing while no user is bound", () => {
    localStorage.setItem("k", "unscoped")
    writeUserString("k", "x")
    writeUserJson("n", 1)
    expect(readUserString("k")).toBeNull()
    expect(readUserJson("n", isNumber)).toBeNull()
    expect({ ...localStorage }).toEqual({ k: "unscoped" })
  })
})

describe("bindUser", () => {
  it("ignores the bound user and refuses another", () => {
    bindUser("u1")
    expect(() => bindUser("u1")).not.toThrow()
    expect(() => bindUser("u2")).toThrow("already bound")
  })

  it("deletes the draft marks from before storage was per user and keeps every user's own", () => {
    for (const key of ["d1", "d2", "d1:u1", "d1:u2"])
      localStorage.setItem(`pypsa-feedback-draft-sent:${key}`, "1")
    bindUser("u1")
    expect(
      Object.keys(localStorage)
        .filter((key) => key.includes("draft-sent"))
        .sort(),
    ).toEqual(["pypsa-feedback-draft-sent:d1:u1", "pypsa-feedback-draft-sent:d1:u2"])
  })

  it("hydrates a registered store from the user's key", () => {
    const store = countStore("bind-stored")
    localStorage.setItem("bind-stored:u1", blob(7))
    expect(store.getState().count).toBe(0)
    bindUser("u1")
    expect(store.getState()).toEqual({ count: 7, label: "live" })
  })

  it("leaves live state alone when the user has nothing stored", () => {
    const store = countStore("bind-empty")
    store.setState({ count: 3 })
    bindUser("u1")
    expect(store.getState().count).toBe(3)
  })

  it("stores a store's state under the user's key, and only once bound", () => {
    const store = countStore("bind-write")
    store.setState({ count: 1 })
    expect(localStorage.length).toBe(0)
    bindUser("u1")
    store.setState({ count: 2 })
    expect(localStorage.getItem("bind-write:u1")).toBe(blob(2))
    expect(localStorage.getItem("bind-write")).toBeNull()
  })

  it("hydrates a store created after the bind", () => {
    localStorage.setItem("bind-late:u1", blob(5))
    bindUser("u1")
    expect(countStore("bind-late").getState().count).toBe(5)
  })
})
