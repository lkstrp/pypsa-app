/** The Settings page: the section its URL names, beside the section nav. */
import { Fragment, useEffect } from "react"
import { Navigate, useNavigate, useParams } from "react-router"
import { GlobalPage } from "@/components/global-page"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Card } from "@/components/ui/card"
import { ShellCardHeader, ShellCardPath } from "@/components/ui/shell-card"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useDocumentTitle } from "@/lib/document-title"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { settingsPath, type SettingsSectionId } from "@/lib/settings-sections"
import { useAuth } from "@/lib/stores/auth"
import {
  groupSections,
  resolveSection,
  SETTINGS_SECTIONS,
  useLastSettingsSection,
  type SettingsSectionDef,
} from "./sections"

/** The section list, a column beside the body from `md` up and a row above it below. */
function SettingsNav({
  sections,
  active,
  onPick,
}: {
  sections: readonly SettingsSectionDef[]
  active: SettingsSectionId
  onPick: (id: SettingsSectionId) => void
}) {
  // The list lays out as a row on a phone, so arrow keys and aria follow it.
  const orientation = useIsMobile() ? "horizontal" : "vertical"
  return (
    <Tabs
      orientation={orientation}
      value={active}
      onValueChange={(v) => onPick(v as SettingsSectionId)}
      className="min-w-0 shrink-0 p-2 md:w-55"
    >
      <TabsList
        variant="nav"
        aria-label="Settings sections"
        className="justify-start group-data-horizontal/tabs:h-auto max-md:overflow-x-auto max-md:overflow-y-hidden"
      >
        {groupSections(sections).map((g) => (
          <Fragment key={g.id}>
            <span
              aria-hidden
              className="px-2 pt-3 pb-1 text-xs font-medium text-muted-foreground first:pt-0 max-md:hidden"
            >
              {g.label}
            </span>
            {g.sections.map((s) => (
              <TabsTrigger key={s.id} value={s.id} className="min-h-11 md:min-h-0">
                <s.icon className="size-4 shrink-0" />
                {s.label}
              </TabsTrigger>
            ))}
          </Fragment>
        ))}
      </TabsList>
    </Tabs>
  )
}

export default function SettingsPage() {
  const { section } = useParams()
  const navigate = useNavigate()
  const { authEnabled, mode, modelManagement, instanceSettings } = useAuth()
  const sections = SETTINGS_SECTIONS.filter((s) =>
    s.available({ authEnabled, mode, modelManagement, instanceSettings }),
  )
  const { last, set: setLast } = useLastSettingsSection()
  const current = sections.find((s) => s.id === section)
  const currentId = current?.id
  useEffect(() => {
    if (currentId) setLast(currentId)
  }, [currentId, setLast])
  useDocumentTitle(current && `Settings · ${current.label}`)

  if (!current) {
    const target = section
      ? "general"
      : resolveSection(
          last,
          sections.map((s) => s.id),
        )
    return <Navigate to={settingsPath(target)} replace />
  }

  return (
    <GlobalPage
      width="settings"
      header={
        <ShellCardHeader>
          <ShellCardPath segments={["Settings", current.label]} />
        </ShellCardHeader>
      }
      aside={
        <SettingsNav
          sections={sections}
          active={current.id}
          // Replaced, so one Back leaves Settings.
          onPick={(id) => navigate(settingsPath(id), { replace: true })}
        />
      }
    >
      <div data-slot="settings-content" className="flex flex-col gap-4">
        <p className="text-sm text-muted-foreground">{current.description}</p>
        <QueryBoundary resetKey={current.id}>
          {current.framing === "card" ? (
            <Card variant="settings">
              <current.Component />
            </Card>
          ) : (
            <current.Component />
          )}
        </QueryBoundary>
      </div>
    </GlobalPage>
  )
}
