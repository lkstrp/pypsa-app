import { AgentModelsPanel } from "../AgentModelsPanel"

/**
 * The instance-wide assistant connection and its curated model table.
 * AgentModelsPanel owns its containers, so this stays a passthrough.
 */
export function ModelsTab() {
  return <AgentModelsPanel />
}
