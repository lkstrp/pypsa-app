import type { DoorErrorBody } from "@/lib/api/workdir-download"

/** What a file's door state says, shared with the surfaces that show it outside a chart frame. */
export function fileStateText(state: DoorErrorBody): string {
  const path = state.path ?? "the file"
  const message: Record<string, string> = {
    live: `A run is live; ${path} is not settled`,
    missing: `${path} not found`,
  }
  return message[state.state] ?? state.detail
}
