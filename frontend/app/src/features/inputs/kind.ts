import { createElement, lazy, useMemo } from "react"
import { FolderInput } from "lucide-react"
import { useProjectNetworks } from "@/lib/api/queries"
import { encodeUrlPath } from "@/lib/url-path"
import type { TabKind } from "@/workspace"
import { INPUTS_FIELDS } from "./fields"

/** A run folder's Inputs board: the model's input figures over that run's files. */
export type InputsDescriptor = { kind: "inputs"; run: string; projectId: string }

/** One explorer row per run folder the project's solved networks sit in. */
type InputsRow = { run: string }

/** Percent-decoding that leaves a malformed escape as typed rather than throwing. */
function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch (e) {
    if (e instanceof URIError) return value
    throw e
  }
}

export const INPUTS_KIND = {
  id: "inputs",
  segment: "inputs",
  isDescriptor: (v): v is InputsDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "inputs" &&
    typeof (v as { run?: unknown }).run === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  // Run folder names repeat across projects.
  key: (desc) => `${desc.projectId}/${desc.run}`,
  encodeId: (desc) => encodeUrlPath(desc.run),
  decodeId: (raw, projectId) => {
    const run = safeDecode(raw.endsWith("/") ? raw.slice(0, -1) : raw)
    return run ? { kind: "inputs", run, projectId } : null
  },
  fields: INPUTS_FIELDS,
  sections: [
    {
      id: "inputs",
      label: "Inputs",
      unseenLabel: "New inputs",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.BoardSection }))),
    },
  ],
  defaultSection: () => "inputs",
  content: lazy(() => import("./InputsTab")),
  inspector: [],
  Watch: lazy(() => import("@/features/boards/watch")),
  Icon: FolderInput,
  useName: (desc) => `Inputs · ${desc.run}`,
  useOwner: (desc) => ({ projectId: desc.projectId }),
  references: false,
  explorer: {
    label: "Inputs",
    order: 1.5,
    empty: "A run's input figures show here once its networks are in the project.",
    useList: (projectId) => {
      const { data } = useProjectNetworks(projectId)
      const key = (data?.data ?? []).flatMap((n) => n.run_folder ?? []).join("\n")
      // A stable array while the run folders stay the same.
      const items = useMemo(
        () =>
          data
            ? [...new Set(key ? key.split("\n") : [])].sort().map((run) => ({ run }))
            : undefined,
        [data, key],
      )
      return { items }
    },
    rowOf: (row, projectId) => ({
      desc: { kind: "inputs", run: row.run, projectId },
      label: row.run,
      icon: createElement(FolderInput, { className: "size-3.5 shrink-0 text-muted-foreground" }),
    }),
    actions: () => [],
    categoryActions: () => [],
  },
} as const satisfies TabKind<InputsDescriptor, InputsDescriptor, InputsRow>
