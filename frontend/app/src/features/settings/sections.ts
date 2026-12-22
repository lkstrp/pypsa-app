/** The Settings dialog's sections in display order, each gated on the capabilities it needs. */
import type { ComponentType } from "react"
import {
  Bot,
  Gauge,
  Info,
  Keyboard,
  Server,
  SlidersHorizontal,
  UserRound,
  type LucideIcon,
} from "lucide-react"
import { create } from "zustand"
import { SETTINGS_SECTION_IDS, type SettingsSectionId } from "@/lib/settings-sections"
import type { AuthState } from "@/lib/stores/auth"
import { AgentModelsPanel } from "@/features/admin"
import { ShortcutsSection } from "@/features/shortcuts"
import { AboutSection, AccountSection, GeneralSection, InstanceCard, UsageCard } from "./panes"

export type SettingsGroupId = "you" | "installation"

export const SETTINGS_GROUPS: { id: SettingsGroupId; label: string }[] = [
  { id: "you", label: "You" },
  { id: "installation", label: "This installation" },
]

export interface SettingsSectionDef {
  id: SettingsSectionId
  label: string
  description: string
  group: SettingsGroupId
  icon: LucideIcon
  /** `card` sections are wrapped by the host in one settings card, and `own` ones bring their containers. */
  framing: "card" | "own"
  Component: ComponentType
  available: (
    auth: Pick<AuthState, "authEnabled" | "mode" | "modelManagement" | "instanceSettings">,
  ) => boolean
}

/** Keyed by id, so an id without a section fails to compile. */
const DEFS: Record<SettingsSectionId, Omit<SettingsSectionDef, "id">> = {
  general: {
    group: "you",
    icon: SlidersHorizontal,
    framing: "card",
    label: "General",
    description: "The theme follows the OS by default.",
    Component: GeneralSection,
    available: () => true,
  },
  shortcuts: {
    group: "you",
    icon: Keyboard,
    framing: "own",
    label: "Shortcuts",
    description: "Rebind any shortcut. Saved for your account on this browser.",
    Component: ShortcutsSection,
    available: () => true,
  },
  instance: {
    group: "installation",
    icon: Server,
    framing: "card",
    label: "Instance",
    description: "Settings for this installation.",
    Component: InstanceCard,
    available: ({ instanceSettings }) => instanceSettings === "settings_dialog",
  },
  "assistant-model": {
    group: "installation",
    icon: Bot,
    framing: "own",
    label: "Assistant model",
    description: "Any OpenAI-compatible endpoint.",
    Component: AgentModelsPanel,
    available: ({ modelManagement }) => modelManagement === "settings_dialog",
  },
  account: {
    group: "you",
    icon: UserRound,
    framing: "card",
    label: "Account",
    description: "Choose a new password for this account.",
    Component: AccountSection,
    available: ({ authEnabled, mode }) => authEnabled && mode === "authenticated",
  },
  usage: {
    group: "you",
    icon: Gauge,
    framing: "card",
    label: "Usage",
    description: "What you used, by calendar month.",
    Component: UsageCard,
    available: ({ authEnabled, mode }) => !authEnabled || mode === "authenticated",
  },
  about: {
    group: "installation",
    icon: Info,
    framing: "card",
    label: "About",
    description: "Build and session details.",
    Component: AboutSection,
    available: () => true,
  },
}

export const SETTINGS_SECTIONS: SettingsSectionDef[] = SETTINGS_SECTION_IDS.map((id) => ({
  id,
  ...DEFS[id],
}))

/** The rail's groups in order, empty groups dropped. */
export function groupSections(sections: readonly SettingsSectionDef[]) {
  return SETTINGS_GROUPS.map((g) => ({
    ...g,
    sections: sections.filter((s) => s.group === g.id),
  })).filter((g) => g.sections.length > 0)
}

/** Picks the requested section, else the last used, falling back to General when unavailable. */
export function resolveSection(
  requested: SettingsSectionId | undefined,
  last: SettingsSectionId | null,
  available: readonly SettingsSectionId[],
): SettingsSectionId {
  if (requested) return available.includes(requested) ? requested : "general"
  if (last && available.includes(last)) return last
  return "general"
}

/** Not persisted, so a reload opens at General again. */
export const useLastSettingsSection = create<{
  last: SettingsSectionId | null
  set: (last: SettingsSectionId) => void
}>((set) => ({
  last: null,
  set: (last) => set({ last }),
}))
