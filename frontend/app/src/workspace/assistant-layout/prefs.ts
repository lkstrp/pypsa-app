import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"

interface AssistantPrefs {
  /** False pauses the assistant's stage control, which then falls back to reference cards. */
  arrange: boolean
  setArrange: (v: boolean) => void
}

type PrefsData = Pick<AssistantPrefs, "arrange">

const parsePrefs = (raw: unknown): PrefsData => ({
  arrange: isRecord(raw) && typeof raw.arrange === "boolean" ? raw.arrange : true,
})

export const useAssistantPrefs = create<AssistantPrefs>()(
  persist(
    (set) => ({ arrange: true, setArrange: (arrange) => set({ arrange }) }),
    persisted<AssistantPrefs, PrefsData>("pypsa-assistant-prefs", parsePrefs, (s) => ({
      arrange: s.arrange,
    })),
  ),
)
