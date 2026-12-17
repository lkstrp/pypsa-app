import { isStageEmpty, openTab, useLayoutStore } from "@/workspace"

/** Open Home as a tab. An empty stage already shows Home, so only the mobile chat in front of it goes. */
export function openHome(projectId: string): void {
  const store = useLayoutStore.getState()
  if (isStageEmpty(store)) return store.showEditor()
  openTab({ kind: "home", projectId })
}
