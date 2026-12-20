import { Suspense } from "react"
import {
  kindOf,
  TabProvider,
  useDescriptor,
  useTabEntry,
  type SingleDescriptor,
  type TabKind,
} from "@/workspace"
import { PaneSkeleton } from "@/workspace/stage/PaneSkeleton"
import { Separator } from "@/components/ui/separator"

function Half({ desc, groupId }: { desc: SingleDescriptor; groupId: string }) {
  const kind = kindOf(desc) as TabKind
  const name = kind.useName(desc as never)
  const Content = kind.content
  return (
    <section data-compare-half={desc.kind} className="flex min-w-0 flex-1 basis-0 flex-col">
      <header className="flex h-8 shrink-0 items-center gap-1.5 px-3 text-sm">
        <kind.Icon className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate font-medium">{name ?? kind.id}</span>
      </header>
      <Separator />
      <div className="min-h-0 flex-1 overflow-auto">
        {/* Keyed by surface, so the half shares its view state with the same surface as a tab. */}
        <TabProvider groupId={groupId} desc={desc}>
          <Suspense fallback={<PaneSkeleton />}>
            <Content />
          </Suspense>
        </TabProvider>
      </div>
    </section>
  )
}

/** The compare tab: two surfaces at a fixed 50/50. */
export default function CompareView() {
  const { a, b } = useDescriptor("compare")
  const { groupId } = useTabEntry()
  return (
    <div className="flex h-full min-h-0">
      <Half desc={a} groupId={groupId} />
      <Separator orientation="vertical" />
      <Half desc={b} groupId={groupId} />
    </div>
  )
}
