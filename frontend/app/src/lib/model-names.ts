/**
 * Pure id-shaping helpers for a catalogue of provider-qualified model ids
 * (e.g. `openai/gpt-4o`), used by the models panel's grouping.
 */
import type { ModelManagement } from "@/lib/stores/auth"

/** Everything before the last "/", "" when the id carries no provider prefix. */
export function splitModelId(id: string): { prefix: string; name: string } {
  const i = id.lastIndexOf("/")
  return i === -1 ? { prefix: "", name: id } : { prefix: id.slice(0, i), name: id.slice(i + 1) }
}

export type ModelsTarget =
  | { kind: "dialog"; section: "assistant-model" }
  | { kind: "link"; to: "/admin/models" }

/**
 * Where "Manage models…" goes. The settings dialog opens at Assistant model,
 * the admin page links to the admin models tab.
 */
export function modelsTarget(modelManagement: NonNullable<ModelManagement>): ModelsTarget {
  return modelManagement === "settings_dialog"
    ? { kind: "dialog", section: "assistant-model" }
    : { kind: "link", to: "/admin/models" }
}
