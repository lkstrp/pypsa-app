import { createContext, use, useState, type ReactNode } from "react"
import { createPortal } from "react-dom"

const AdminActionContext = createContext<{
  target: HTMLElement | null
  setTarget: (el: HTMLElement | null) => void
} | null>(null)

/** Holds the DOM node in the admin header where the active section's primary action lands. */
export function AdminActionSlot({ children }: { children: ReactNode }) {
  const [target, setTarget] = useState<HTMLElement | null>(null)
  return <AdminActionContext value={{ target, setTarget }}>{children}</AdminActionContext>
}

function useAdminActionContext() {
  const ctx = use(AdminActionContext)
  if (!ctx) throw new Error("AdminAction and AdminActionTarget must render inside AdminActionSlot")
  return ctx
}

/** The spot in the header that `AdminAction` renders into. */
export function AdminActionTarget() {
  const { setTarget } = useAdminActionContext()
  return <div ref={setTarget} className="ml-auto flex items-center gap-2" />
}

/** Portals a section's primary button into the header, so its state stays in the section. */
export function AdminAction({ children }: { children: ReactNode }) {
  const { target } = useAdminActionContext()
  return target ? createPortal(children, target) : null
}
