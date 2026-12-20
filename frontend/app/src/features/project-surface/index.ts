import { createElement, lazy, type ComponentType } from "react"
import type { TabDescriptor, TabKind } from "@/workspace"

/** The descriptor of a surface there is one of per project, with no id of its own. */
export type ProjectSurfaceDescriptor<K extends string> = { kind: K; projectId: string }

/** The panel a project surface shows, handed the current project and how to open what it lists. */
export type ProjectSurfacePanel = ComponentType<{
  projectId: string
  onOpen: (desc: TabDescriptor) => void
}>

/**
 * A kind for a surface there is one of per project (Home, Runs, Project):
 * the project is its whole identity, so its URL id is empty. `load` imports the
 * panel lazily, which this kind renders for the tab's project.
 */
export function projectSurfaceKind<const K extends string>(
  id: K,
  label: string,
  Icon: ComponentType<{ className?: string }>,
  load: () => Promise<ProjectSurfacePanel>,
  opts: { groupWidth?: number } = {},
) {
  type D = ProjectSurfaceDescriptor<K>
  // The workspace loads with the panel: the kind registry this kind feeds must not import it.
  const content = lazy(async () => {
    const [Panel, { useProjectId, openTab }] = await Promise.all([load(), import("@/workspace")])
    return {
      default: function ProjectSurface() {
        const projectId = useProjectId()
        return projectId ? createElement(Panel, { projectId, onOpen: openTab }) : null
      },
    }
  })
  const fields: readonly never[] = []
  return {
    id,
    segment: id,
    isDescriptor: (v): v is D =>
      !!v &&
      typeof v === "object" &&
      (v as { kind?: unknown }).kind === id &&
      typeof (v as { projectId?: unknown }).projectId === "string",
    key: (desc) => desc.projectId,
    encodeId: () => "",
    decodeId: (raw, projectId) => (raw === "" ? { kind: id, projectId } : null),
    fields,
    sections: [{ id, label, fields, component: content }],
    defaultSection: () => id,
    content,
    inspector: [],
    Icon,
    useName: () => label,
    useOwner: (desc) => ({ projectId: desc.projectId }),
    references: false,
    groupWidth: opts.groupWidth,
  } as const satisfies TabKind<D, D>
}
