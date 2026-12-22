/** Every shortcut by group with its current binding, opened by the shortcut that lists them. */
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { DialogBody } from "@/components/DialogBody"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Kbd } from "@/components/ui/kbd"
import { DEFS } from "@/lib/shortcuts/registry"
import { useBindings } from "@/lib/shortcuts/store"
import { formatBinding } from "@/lib/shortcuts/registry"
import { showDialog, type DialogProps } from "@/lib/stores/dialogs"
import { shortcutGroups } from "./groups"

export function ShortcutListDialog({ onOpenChange }: DialogProps<"shortcuts">) {
  const bindings = useBindings()
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent size="md" tone="ground">
        <DialogHeader>
          <DialogTitle>Keyboard shortcuts</DialogTitle>
          <DialogDescription>What each key does while you work.</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-3">
            {shortcutGroups().map(({ group, ids }) => (
              <section key={group} className="flex flex-col gap-1.5">
                <h3 className="text-xs font-medium text-muted-foreground">{group}</h3>
                <Card variant="settings" role="list">
                  {ids.map((id) => (
                    <div
                      key={id}
                      role="listitem"
                      className="flex items-center justify-between gap-5 px-4 py-1.5 text-sm"
                    >
                      <span>{DEFS[id].label}</span>
                      {bindings[id] ? (
                        <Kbd>{formatBinding(bindings[id])}</Kbd>
                      ) : (
                        <span className="text-xs text-muted-foreground">Not set</span>
                      )}
                    </div>
                  ))}
                </Card>
              </section>
            ))}
          </div>
        </DialogBody>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" className="min-w-24" />}>
            Close
          </DialogClose>
          <Button
            className="min-w-24"
            onClick={() => showDialog({ kind: "settings", section: "shortcuts" })}
          >
            Customize
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
