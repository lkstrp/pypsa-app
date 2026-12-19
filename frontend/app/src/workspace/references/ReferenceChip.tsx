import type { MouseEvent } from "react"
import { Unlink } from "lucide-react"
import { Surface } from "@/components/ui/surface"
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card"
import { openTab, tabHref, useProjectId } from "@/workspace"
import { NotFoundCard } from "./cards"
import { KINDS, type RefKind, type RefKindSpec } from "./kinds"

// Not a Badge: the chip keeps the size and colour of the prose around it.
const CHIP_CLASS = "inline-flex items-center gap-1 px-1 font-medium whitespace-nowrap"

/**
 * An inline `:run{id="…"}` / `:network{…}` / `:report{…}` reference, resolved
 * against the active project. A link with a hover card once resolved, a
 * not-found span once resolution fails, or a pending placeholder while the
 * query runs, never a bare id, since that would send the reader nowhere.
 *
 * `kind` picks the spec out of `KINDS` and hands it to `ReferenceChipFor`,
 * generic over the entity type. Indexing `KINDS` by the union `RefKind`
 * itself would collapse each spec's methods to an unusable intersection.
 */
export function ReferenceChip({ kind, id }: { kind: RefKind; id: string }) {
  if (kind === "run") return <ReferenceChipFor spec={KINDS.run} id={id} />
  if (kind === "network") return <ReferenceChipFor spec={KINDS.network} id={id} />
  return <ReferenceChipFor spec={KINDS.report} id={id} />
}

function ReferenceChipFor<T>({ spec, id }: { spec: RefKindSpec<T>; id: string }) {
  const query = spec.useEntity(id)
  const activeProjectId = useProjectId()
  const entity = query.data

  if (query.isPending) {
    return (
      <Surface variant="reference" className={CHIP_CLASS} render={<span />}>
        {spec.Icon(undefined)}
        {id.slice(0, 8)}
      </Surface>
    )
  }

  const resolved = entity !== undefined && spec.projectId(entity) === activeProjectId

  if (!resolved) {
    return (
      <HoverCard>
        <HoverCardTrigger
          render={
            <span className="inline-flex items-center gap-1 whitespace-nowrap text-muted-foreground">
              <Unlink className="size-3.5" />
              {spec.missingLabel ?? `${spec.noun} ${id.slice(0, 8)} not found`}
            </span>
          }
        />
        <HoverCardContent>
          <NotFoundCard noun={spec.noun} id={id} />
        </HoverCardContent>
      </HoverCard>
    )
  }

  const pid = spec.projectId(entity)
  const Card = spec.Card
  const target = spec.target
  const href = tabHref(target.descriptor(id, pid))
  const onOpen = () => openTab(target.descriptor(id, pid))

  return (
    <HoverCard>
      <HoverCardTrigger
        render={
          <Surface
            variant="reference"
            className={CHIP_CLASS}
            render={
              <a
                href={href}
                onClick={(event: MouseEvent) => {
                  event.preventDefault()
                  onOpen()
                }}
              />
            }
          >
            {spec.Icon(entity)}
            {spec.label(entity)}
          </Surface>
        }
      />
      <HoverCardContent>
        <Card entity={entity} />
      </HoverCardContent>
    </HoverCard>
  )
}
