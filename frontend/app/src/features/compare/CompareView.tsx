import { useMemo } from "react"
import {
  kindOf,
  refOf,
  TabProvider,
  useDescriptor,
  useTabEntry,
  type SingleDescriptor,
  type TabKind,
} from "@/workspace"
import { closeSurface } from "@/workspace/stage/close"
import { nameFallback, resolveSurface } from "@/workspace/stage/surface"
import { SurfaceContent } from "@/workspace/stage/SurfaceContent"
import { Separator } from "@/components/ui/separator"

function Half({
  desc,
  groupId,
  onClose,
}: {
  desc: SingleDescriptor
  groupId: string
  onClose: () => void
}) {
  const kind = kindOf(desc) as TabKind
  const name = kind.useName(desc as never)
  const surface = useMemo(() => resolveSurface(refOf(desc), desc.projectId), [desc])
  return (
    <section data-compare-half={desc.kind} className="flex min-w-0 flex-1 basis-0 flex-col">
      <header className="flex h-8 shrink-0 items-center gap-1.5 px-3 text-sm">
        <kind.Icon className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate font-medium">{name ?? nameFallback(surface.renderer)}</span>
      </header>
      <Separator />
      <div className="min-h-0 flex-1 overflow-auto">
        {/* Keyed by surface, so the half shares its view state with the same surface as a tab. */}
        <TabProvider key={surface.token} groupId={groupId} desc={desc}>
          <SurfaceContent surface={surface} onClose={onClose} />
        </TabProvider>
      </div>
    </section>
  )
}

/** The compare tab: two surfaces at a fixed 50/50. */
export default function CompareView() {
  const compare = useDescriptor("compare")
  const { a, b } = compare
  const { groupId } = useTabEntry()
  const close = () => closeSurface({ ref: refOf(compare), desc: compare })
  return (
    <div className="flex h-full min-h-0">
      <Half desc={a} groupId={groupId} onClose={close} />
      <Separator orientation="vertical" />
      <Half desc={b} groupId={groupId} onClose={close} />
    </div>
  )
}
