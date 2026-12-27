/** Test helpers: put surfaces on the stage with a given view state, and read the state back. */
import type { TabDescriptor } from "../kinds"
import type { TabState } from "../types"
import { listTabs, refKey } from "./model"
import { refOf, useLayoutStore } from "./store"

export const resetLayoutStore = () =>
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)

/**
 * Reset the layout store, make the descriptors' project active and open them in one group
 * (the first is active). `state` is written to the first one's view state as given.
 */
export function seedTabs(
  descs: TabDescriptor[],
  state: Partial<TabState> = {},
  projectId = descs[0]?.projectId,
) {
  resetLayoutStore()
  const store = useLayoutStore.getState()
  store.setActiveProject(projectId ?? null)
  if (descs.length === 0) return
  for (const d of descs) store.open(d)
  store.activate(refOf(descs[0]))
  seedState(descs[0], state)
}

/** The surface keys (`refKey`) of every tab on a project's stage, groups left to right. */
export function stageKeys(projectId = useLayoutStore.getState().activeProjectId): string[] {
  const slice = projectId ? useLayoutStore.getState().projects[projectId] : undefined
  return slice ? listTabs(slice.history.present).map((t) => refKey(t.ref)) : []
}

/** Write a surface's view state directly, as a stored blob would hold it. */
function seedState(desc: TabDescriptor, state: Partial<TabState>) {
  const key = refKey(refOf(desc))
  useLayoutStore.setState((s) => {
    const slice = s.projects[desc.projectId]
    const full: TabState = {
      fields: state.fields ?? {},
      scratch: state.scratch ?? {},
    }
    return {
      projects: {
        ...s.projects,
        [desc.projectId]: {
          ...slice,
          viewState: { ...slice.viewState, [key]: full },
        },
      },
    }
  })
}

/** A surface's view state, empty when it has none. */
export function tabStateOf(desc: TabDescriptor): TabState {
  const key = refKey(refOf(desc))
  return (
    useLayoutStore.getState().projects[desc.projectId]?.viewState[key] ?? {
      fields: {},
      scratch: {},
    }
  )
}

/** A chart tab, of a kind that opens beside. */
export const itemDesc = (id: string, projectId: string): TabDescriptor => ({
  kind: "chart",
  id,
  projectId,
})
