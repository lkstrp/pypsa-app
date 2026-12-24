import { createContext } from "react"

/** The project of the chat session being shown, for the chat charts inside it. */
export const ChatProjectContext = createContext<string | null>(null)

/** The chat session being shown. */
export const ChatSessionContext = createContext<string | undefined>(undefined)
