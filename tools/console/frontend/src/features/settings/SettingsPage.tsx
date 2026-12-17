/** The settings route. Wraps the existing panel until the Settings phase. */
import { Header } from "@/components/shell/Header"
import { SettingsPanel } from "./SettingsPanel"

export function SettingsPage() {
  return (
    <div className="flex h-full flex-col">
      <Header breadcrumb="Settings" />
      <div className="flex-1 overflow-auto">
        <SettingsPanel />
      </div>
    </div>
  )
}
