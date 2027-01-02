/**
 * Browser storage that belongs to one user. `AuthProvider` binds the document to them before
 * anything renders as signed in, and every key here carries their id. While nobody is bound,
 * reads give null and writes do nothing.
 */
import { useSyncExternalStore } from "react"
import { createJSONStorage, type PersistOptions } from "zustand/middleware"
import { persisted } from "./persisted"
import { readJson, readString, removeString, storedKeys, writeJson, writeString } from "./storage"

/** The user key when auth is off. */
export const LOCAL_USER = "local"

/** Who is signed in, for the browser's other open documents. */
const SIGNED_IN_KEY = "pypsa-signed-in-user"

/** Keys from before storage was per user, deleted because their owner is unknown. */
const UNSCOPED_KEYS = [
  "pypsa-layout",
  "pypsa-assistant-turns",
  "pypsa-sidebar",
  "pypsa-assistant-sessions",
  "pypsa-file-chooser",
  "pypsa-workspace",
  "pypsa-workspace-layout",
  "pypsa-editor-tabs",
]

/** The same for the draft marks, one key per draft. A per-user key has a second colon. */
const UNSCOPED_DRAFT_KEY = /^pypsa-feedback-draft-sent:[^:]*$/

interface PersistedStore {
  persist: { getOptions: () => { name?: string }; rehydrate: () => Promise<void> | void }
}

let bound: string | null = null
let userLeft = false
const stores = new Set<PersistedStore>()
const listeners = new Set<() => void>()

const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

function setBound(user: string | null): void {
  bound = user
  for (const listener of listeners) listener()
}

const scoped = (key: string) => (bound === null ? null : `${key}:${bound}`)

/** The user this document serves, or null before the bind. */
export function useBoundUser(): string | null {
  return useSyncExternalStore(subscribe, () => bound)
}

function dropUnscopedKeys(): void {
  for (const key of UNSCOPED_KEYS) removeString(key)
  for (const key of storedKeys()) if (UNSCOPED_DRAFT_KEY.test(key)) removeString(key)
}

/**
 * Binds this document to `user` and hydrates the registered stores. Throws for a second user,
 * since the state in memory belongs to the first.
 */
export function bindUser(user: string): void {
  if (bound === user) return
  if (bound !== null) throw new Error("This document is already bound to another user.")
  dropUnscopedKeys()
  setBound(user)
  writeString(SIGNED_IN_KEY, user)
  for (const { persist } of stores) {
    // Hydrating from nothing would overwrite live state with the parser's defaults.
    if (readUserString(persist.getOptions().name ?? "") !== null) void persist.rehydrate()
  }
}

/** Marks that the session may no longer be this document's user's, which stops its writes. */
export function setUserLeft(left: boolean): void {
  userLeft = left
}

export const hasUserLeft = () => userLeft

/** Tells the browser's other open documents that the user signed out. */
export function announceSignOut(): void {
  removeString(SIGNED_IN_KEY)
}

/** Calls `listener` when another document signs this one's user out or binds someone else. */
export function onUserChangedElsewhere(listener: () => void): () => void {
  const onStorage = (e: StorageEvent) => {
    if (e.key === SIGNED_IN_KEY && bound !== null && e.newValue !== bound) listener()
  }
  window.addEventListener("storage", onStorage)
  return () => window.removeEventListener("storage", onStorage)
}

export function readUserString(key: string): string | null {
  const name = scoped(key)
  return name === null ? null : readString(name)
}

export function writeUserString(key: string, value: string): void {
  const name = scoped(key)
  if (name !== null) writeString(name, value)
}

export function readUserJson<T>(key: string, validate: (v: unknown) => v is T): T | null {
  const name = scoped(key)
  return name === null ? null : readJson(name, validate)
}

export function writeUserJson(key: string, value: unknown): void {
  const name = scoped(key)
  if (name !== null) writeJson(name, value)
}

const userStorage = {
  getItem: readUserString,
  setItem: writeUserString,
  removeItem: (key: string) => {
    const name = scoped(key)
    if (name !== null) removeString(name)
  },
}

/** `persisted` under the bound user's key. Pair it with `rehydrateOnBind`. */
export function persistedPerUser<S, P>(
  key: string,
  parse: (raw: unknown) => Partial<S>,
  partialize: (s: S) => P,
): PersistOptions<S, P> {
  return {
    ...persisted(key, parse, partialize),
    storage: createJSONStorage<P>(() => userStorage),
  }
}

/** Hydrates a `persistedPerUser` store at the bind. One created later hydrates at creation. */
export function rehydrateOnBind(store: PersistedStore): void {
  stores.add(store)
}

/** Unbinds the document as a page load would. The registered stores stay. For tests. */
export function resetUserStorage(): void {
  userLeft = false
  setBound(null)
}
