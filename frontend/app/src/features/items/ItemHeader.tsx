/** The one row of an item tab, its subject on the left and its actions on the right. */
import { useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { Download, FileSpreadsheet, Info } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { AddToReportMenu, AdjustInChat } from "@/features/assistant"
import { DocumentHistory } from "@/features/documents"
import { documentKeys, markListed, useProject } from "@/lib/api/queries"
import type { DocumentResponse } from "@/lib/api/types"
import { canEdit } from "@/lib/roles"
import { Toolbar } from "@/workspace"
import type { ItemKind } from "./kind"
import type { Drawn } from "./bodies"
import type { ItemRenderer } from "./renderers"

export function ItemHeader({
  projectId,
  document: doc,
  kind,
  renderer,
  text,
  drawn,
}: {
  projectId: string
  document: DocumentResponse
  kind: ItemKind
  renderer: ItemRenderer
  text: string
  drawn: Drawn | null
}) {
  const [about, setAbout] = useState(false)
  const qc = useQueryClient()
  const { data: project } = useProject(projectId)
  const editable = !!project && canEdit(project.effective_role)

  return (
    <>
      <Toolbar
        end={
          <div role="toolbar" aria-label="Item actions" className="flex items-center gap-1">
            {editable && (
              <AdjustInChat
                variant="icon"
                projectId={projectId}
                target={{ kind, address: doc.address, title: doc.name }}
              />
            )}
            {renderer.png && (
              <IconButton
                label="Download PNG"
                disabled={!drawn?.png}
                onClick={() => drawn?.png?.(doc.name)}
              >
                <Download />
              </IconButton>
            )}
            {(!drawn || drawn.csv) && (
              <IconButton
                label="Download CSV"
                disabled={!drawn?.csv}
                onClick={() => drawn?.csv?.(doc.name)}
              >
                <FileSpreadsheet />
              </IconButton>
            )}
            <IconButton label={renderer.about} onClick={() => setAbout(true)}>
              <Info />
            </IconButton>
            <AddToReportMenu
              projectId={projectId}
              address={doc.address}
              onAdded={() => {
                markListed(qc, doc.id)
                void qc.invalidateQueries({ queryKey: documentKeys.detail(doc.id), exact: true })
              }}
            />
          </div>
        }
      >
        <span className="min-w-0 flex-1 truncate pl-1" title={text}>
          {text}
        </span>
      </Toolbar>
      <Dialog open={about} onOpenChange={setAbout}>
        <DialogContent className="max-h-viewport-85 overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{renderer.about}</DialogTitle>
            <DialogDescription>{doc.name}</DialogDescription>
          </DialogHeader>
          <DocumentHistory
            projectId={doc.project_id}
            documentId={doc.id}
            canRestore={canEdit(doc.effective_role)}
            onOriginOpened={() => setAbout(false)}
          />
        </DialogContent>
      </Dialog>
    </>
  )
}
