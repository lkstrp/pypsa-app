/**
 * The workspace engine: the one stage of panes and tabs. The layout store is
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
  allFields,
  fieldOf,
  kindOf,
  type DescriptorOf,
  type FieldName,
  type FieldValue,
  type ScratchOf,
  type ScratchSection,
  type TabDescriptor,
  type TabKindId,
} from "./kinds"
export { registerRenderer, rendererOf, renderers, type Renderer } from "./registry"
export { PlaceholderSurface } from "./PlaceholderSurface"
export type { FieldCodec } from "./field-codecs"
export type {
  ExplorerCtx,
  ExplorerKind,
  ExplorerGroupSpec,
  ExplorerList,
  ExplorerRowSpec,
  FieldDef,
  RowMenuItem,
  ScratchDef,
  SectionDef,
  SurfaceAnchor,
  SurfaceDescriptor,
  SurfaceOwner,
  TabKind,
} from "./types"
export {
  normalizeField,
  pushFields,
  resolveLocation,
  resolveTab,
  tabHref,
  tabKey,
  type FieldPatch,
  type ResolvedTab,
} from "./codec"
export { finishRename, useRenameStore, type Renaming } from "./rename"
export {
  clearUnseen,
  markUnseen,
  observe,
  retain,
  show,
  unseenLabels,
  useUnseen,
  useUnseenMap,
} from "./attention"
export { openReportIds, viewContext } from "./view-context"
export { useAssistantPrefs } from "./assistant-layout/prefs"
export {
  LAYOUT_APPLIED_KEY,
  applyPending,
  dismissPending,
  layoutCallbacks,
  receiveLayout,
} from "./assistant-layout/controller"
export { usePendingLayout } from "./assistant-layout/pending"
export {
  focusedReportId,
  fromWireLayout,
  fromWireSurface,
  toWireSurface,
} from "./assistant-layout/wire"
export { openTab, showChat, toggleChat } from "./actions"
export { DEFAULT_FRAME, type FrameState } from "./layout/persistence"
export type { ScratchPatch, TabEntry, TabState } from "./types"
export {
  type TabContextValue,
  setFocusedFields,
  useDescriptor,
  useFocusedDescriptor,
  useOpenDescriptors,
  useProjectId,
  useScratch,
  useSetFields,
  useTabEntry,
  useTabField,
} from "./hooks"
export { TabProvider } from "./TabProvider"
export {
  LAYOUT_STORAGE_KEY,
  activeSlice,
  canRedo,
  canUndo,
  descOf,
  focusedPane,
  focusedRef,
  isStageEmpty,
  refOf,
  useLayoutStore,
  useRecentSurfaces,
} from "./layout/store"
export {
  ENTRY_DRAG,
  Stage,
  beginPicking,
  stageDropOp,
  useEntryDrag,
  usePickingLit,
  type DragSource,
  type DropOp,
  type DropTarget,
} from "./stage"
export { clearDirty, isDirtyKey, markDirty, removeProject } from "./close"
export { UrlSync } from "./UrlSync"
export { TabPage } from "./TabPage"
export { TabWatchers } from "./TabWatchers"
export { InsideTabPage } from "./section-context"
export { SectionBar } from "./SectionBar"
export { Toolbar } from "./Toolbar"
export { WorkspaceFrame } from "./WorkspaceFrame"
export { ChatToggle } from "./ChatToggle"
export { WorkspaceTitle } from "./WorkspaceTitle"
export { useChatShowing } from "./use-chat-showing"
