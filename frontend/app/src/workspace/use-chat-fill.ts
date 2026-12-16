/**
 * Whether the chat fills the whole frame and cannot be hidden: the stage has
 * no open tabs. Kept out of WorkspaceFrame.tsx for the
 * fast-refresh only-export-components lint rule.
 */
import { isStageEmpty, useLayoutStore } from "./layout/store"

export const useChatFill = (): boolean => useLayoutStore(isStageEmpty)
