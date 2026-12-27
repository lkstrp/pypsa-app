/**
 * The workspace engine: the one stage of groups and tabs. The layout store is
 * the source of truth, the URL hash projects it, and `UrlSync` is the only writer.
 *
 * Two doors open a tab. `tabHref` builds the link for anything a user may
 * middle-click or copy (`UrlSync` absorbs the navigation); `openTab` is for
 * programmatic opens.
 *
 * Kind cycle rule: `kinds.ts` imports each `features/<kind>/kind.ts` deep; a
 * `kind.ts` imports `@/workspace` as types only and lazy-loads its renderers.
 */
export {
  KINDS,
  kindOf,
  type DescriptorOf,
  type SingleDescriptor,
  type TabDescriptor,
  type TabKindId,
} from "./kinds"
export { rendererOf, renderers } from "./registry"

export type {
  ExplorerCtx,
  ExplorerGroupSpec,
  ExplorerRowSpec,
  FieldDef,
  RowMenuItem,
  ScratchDef,
  TabActionCtx,
  TabKind,
} from "./types"
export { tabHref, tabKey } from "./codec"
export { useItemFocus } from "./focus"
export { highlightTab } from "./highlight"
export { addressTab, reveal } from "./reveal"
export { finishRename, useRenameStore, type Renaming } from "./rename"
export { observe, show, unseenLabels, useUnseen, useUnseenMap } from "./attention"
export { openReportIds, viewContext } from "./view-context"
export {
  layoutCallbacks,
  noteKeptTabs,
  turnLedger,
  useKeptTabs,
  watchSession,
} from "./assistant-layout/controller"
export { keptTabs, revertTurn } from "./layout/assistant"
export type { TurnRef } from "./layout/history"
export { descriptorOf, focusedReportId } from "./assistant-layout/wire"
export {
  canNewGroup,
  closeFocusedTab,
  newGroupFromFocused,
  openInNewGroup,
  openItemTab,
  openTab,
  showChat,
  switchTab,
  toggleChatHidden,
  toggleInspector,
} from "./actions"
export { DEFAULT_FRAME } from "./layout/persistence"
export { useClosedByWindow } from "./window-fit"
export type { TabEntry, TabState } from "./types"
export {
  setFocusedFields,
  useDescriptor,
  useFocusedDescriptor,
  useOpenDescriptors,
  useProjectId,
  useScratch,
  useShownKeys,
  useSetFields,
  useTabBridge,
  useTabEntry,
  useTabField,
} from "./hooks"
export { TabProvider } from "./TabProvider"
export { useKeptScroll } from "./use-kept-scroll"
export {
  activeSlice,
  canRedo,
  canUndo,
  descOf,
  focusedGroup,
  focusedRef,
  inspectorOpen,
  isStageEmpty,
  refOf,
  useLayoutStore,
  useRecentSurfaces,
} from "./layout/store"
export { replaceLayout, setTurnUndoer } from "./stage/close"
export { Stage, beginPicking, useEntryDrag, usePickingLit } from "./stage"
export { clearDirty, isDirtyKey, markDirty, removeProject } from "./close"
export { UrlSync } from "./UrlSync"
export { TabPage } from "./TabPage"
export { PaneSkeleton } from "./stage/PaneSkeleton"
export { TabWatchers } from "./TabWatchers"

export { Toolbar } from "./Toolbar"
export { WorkspaceFrame } from "./WorkspaceFrame"
export { ChatToggle } from "./ChatToggle"
export { UndoRedo } from "./stage/UndoRedo"
export { useChatOnly } from "./chat-only"
