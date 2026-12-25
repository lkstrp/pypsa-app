/** The Settings section ids and addresses, outside the feature so the shell can import them. */
export const SETTINGS_SECTION_IDS = [
  "general",
  "shortcuts",
  "instance",
  "assistant-model",
  "account",
  "usage",
  "about",
] as const

export type SettingsSectionId = (typeof SETTINGS_SECTION_IDS)[number]

/** Without a section, the page picks the last used one. */
export function settingsPath(section?: SettingsSectionId): string {
  return section ? `/settings/${section}` : "/settings"
}

/** Links to Settings replace the history entry from here, so one Back leaves Settings. */
export function isSettingsPath(pathname: string): boolean {
  return pathname === settingsPath() || pathname.startsWith(`${settingsPath()}/`)
}
