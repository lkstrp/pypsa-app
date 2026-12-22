/** Settings over the open page, its section list beside a pane that scrolls in a `DialogBody`. */
import { Fragment, useEffect, useRef, useState } from "react"
import { DialogBody } from "@/components/DialogBody"
import { Card } from "@/components/ui/card"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import type { DialogProps } from "@/lib/stores/dialogs"
import { useAuth } from "@/lib/stores/auth"
import {
  groupSections,
  resolveSection,
  SETTINGS_SECTIONS,
  useLastSettingsSection,
} from "./sections"

export function SettingsDialog({ request, onOpenChange }: DialogProps<"settings">) {
  const { section } = request
  const { authEnabled, mode, modelManagement, instanceSettings } = useAuth()
  const sections = SETTINGS_SECTIONS.filter((s) =>
    s.available({ authEnabled, mode, modelManagement, instanceSettings }),
  )
  const { last, set: setLast } = useLastSettingsSection()
  const [selected, setSelected] = useState(() =>
    resolveSection(
      section,
      last,
      sections.map((s) => s.id),
    ),
  )
  useEffect(() => setLast(selected), [selected, setLast])

  const current = sections.find((s) => s.id === selected) ?? sections[0]
  // Focus starts on the open section, not the first one, so only one item reads as current.
  const currentTab = useRef<HTMLButtonElement>(null)
  // Below md the list lays out as a row (`index.css`), so arrow keys and aria follow it.
  const orientation = useIsMobile() ? "horizontal" : "vertical"

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent size="xl" tone="ground" initialFocus={currentTab}>
        <Tabs
          orientation={orientation}
          value={current.id}
          onValueChange={(v) => setSelected(v as typeof selected)}
          className="min-h-0 flex-1 gap-0 max-md:flex-col"
        >
          <div data-slot="settings-nav">
            <DialogTitle data-slot="settings-title">Settings</DialogTitle>
            <TabsList
              variant="nav"
              aria-label="Settings sections"
              className="justify-start group-data-horizontal/tabs:h-auto"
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
                    <TabsTrigger
                      key={s.id}
                      value={s.id}
                      ref={s.id === current.id ? currentTab : undefined}
                      className="min-h-11 md:min-h-0"
                    >
                      <s.icon className="size-4 shrink-0" />
                      {s.label}
                    </TabsTrigger>
                  ))}
                </Fragment>
              ))}
            </TabsList>
          </div>
          <section
            aria-labelledby="settings-section-title"
            data-slot="settings-content"
            className="min-h-0 min-w-0 flex-1"
          >
            <DialogBody className="m-0 px-6.5 pt-5 pb-8">
              <div className="flex flex-col gap-1 pr-8">
                <h3 id="settings-section-title" data-slot="settings-heading">
                  {current.label}
                </h3>
                <p className="text-xs text-muted-foreground">{current.description}</p>
              </div>
              {current.framing === "card" ? (
                <Card variant="settings">
                  <current.Component />
                </Card>
              ) : (
                <current.Component />
              )}
            </DialogBody>
          </section>
        </Tabs>
      </DialogContent>
    </Dialog>
  )
}
