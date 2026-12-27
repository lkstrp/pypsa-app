/** A chart or table document as a workspace tab, always its current version. */
import { useState } from "react"
import { useDocument } from "@/lib/api/queries"
import { ApiError, isNotFound } from "@/lib/api/errors"
import type { ChartDefinition, TableDefinition } from "@/lib/api/types"
import { PaneSkeleton } from "@/workspace/stage/PaneSkeleton"
import { useTabEntry } from "@/workspace"
import { gist } from "./gist"
import { ItemHeader } from "./ItemHeader"
import type { Drawn } from "./bodies"
import { ITEM_RENDERERS } from "./renderers"

export default function ItemTab() {
  const { desc } = useTabEntry().entry
  const { projectId, id } = desc as { projectId: string; id: string }
  // A delete elsewhere leaves cached data, so the 404 has to throw past it.
  const { data: doc } = useDocument(projectId, id, { throwOnError: isNotFound })
  // Tagged with its definition, so a new version has no downloads until it is drawn.
  const [held, setHeld] = useState<{ definition: unknown; drawn: Drawn } | null>(null)

  if (!doc) return <PaneSkeleton />
  // The document read takes any kind, so an id of another kind is missing here.
  if (doc.kind !== desc.kind || (doc.kind !== "chart" && doc.kind !== "table"))
    throw new ApiError(404, "")
  const renderer = ITEM_RENDERERS[doc.kind]
  const definition: ChartDefinition | TableDefinition = doc.body.definition
  const drawn = held?.definition === definition ? held.drawn : null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ItemHeader
        projectId={projectId}
        document={doc}
        kind={doc.kind}
        renderer={renderer}
        text={doc.body.caption || gist(definition, drawn)}
        drawn={drawn}
      />
      <div className="flex min-h-0 flex-1 flex-col p-2">
        <renderer.Body
          projectId={projectId}
          definition={definition}
          onDrawn={(next) => setHeld(next && { definition, drawn: next })}
        />
      </div>
    </div>
  )
}
