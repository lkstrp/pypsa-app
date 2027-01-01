/**
 * Remembers the last folder browsed in the directory-registration file chooser,
 * across dialog opens, per user. Undefined means "let the server choose", which is cwd.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord } from "@/lib/persisted"
import { persistedPerUser, rehydrateOnBind } from "@/lib/user-storage"

interface FileChooserStore {
  lastDir: string | undefined
  setLastDir: (path: string) => void
}

export const useFileChooserStore = create<FileChooserStore>()(
  persist(
    (set) => ({
      lastDir: undefined,
      setLastDir: (path) => set({ lastDir: path }),
    }),
    persistedPerUser<FileChooserStore, Pick<FileChooserStore, "lastDir">>(
      "pypsa-file-chooser",
      (raw) => (isRecord(raw) && typeof raw.lastDir === "string" ? { lastDir: raw.lastDir } : {}),
      (s) => ({ lastDir: s.lastDir }),
    ),
  ),
)

rehydrateOnBind(useFileChooserStore)
