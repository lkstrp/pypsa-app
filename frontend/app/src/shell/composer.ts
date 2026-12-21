import { showChat } from "@/workspace"

const COMPOSER_INPUT = '[data-slot="ai-prompt-input"] textarea'

/** Whether a route mounts the assistant column, the only composer: `projects/new` and `projects/:projectId/*`. */
export const routeHasComposer = (pathname: string): boolean => /^\/projects\/[^/]+/.test(pathname)

/** Focus the chat composer, showing the chat first in a workspace and looking the field up on the next frame once mounted. */
export function focusComposer(inWorkspace: boolean): void {
  if (inWorkspace) showChat()
  requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(COMPOSER_INPUT)?.focus())
}
