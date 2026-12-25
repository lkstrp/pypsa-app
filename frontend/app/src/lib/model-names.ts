/**
 * Pure id-shaping helpers for a catalogue of provider-qualified model ids
 * (e.g. `openai/gpt-4o`), used by the models panel's grouping.
 */
import { settingsPath } from "@/lib/settings-sections"
import type { ModelManagement } from "@/lib/stores/auth"

/** Everything before the last "/", "" when the id carries no provider prefix. */
export function splitModelId(id: string): { prefix: string; name: string } {
  const i = id.lastIndexOf("/")
  return i === -1 ? { prefix: "", name: id } : { prefix: id.slice(0, i), name: id.slice(i + 1) }
}

/** Where managing models leads, the Settings section or the admin tab. */
export function modelsTarget(modelManagement: NonNullable<ModelManagement>): string {
  return modelManagement === "settings_page" ? settingsPath("assistant-model") : "/admin/models"
}
