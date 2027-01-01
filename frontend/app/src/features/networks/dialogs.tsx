import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { useNavigate } from "react-router"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Dropzone } from "@/components/ui/dropzone"
import { Field, FieldDescription } from "@/components/ui/field"
import { toast, useCreateProject, useUploadNetwork } from "@/lib/api/queries"
import { networkRefusal } from "@/lib/network-format"
import { stemOf } from "@/lib/stem"
import { useAuth } from "@/lib/stores/auth"
import type { DialogProps } from "@/lib/stores/dialogs"

/**
 * `initialFile` preloads the dropzone's pick, which is what a drop onto the list starts.
 * `projectId` files the new network under that project when opened inside a
 * workspace. Without one, the dialog creates a project of its own, named
 * after the picked file's stem, and imports into that instead.
 */
export function UploadNetworkDialog({ request, onOpenChange }: DialogProps<"upload-network">) {
  const { file: initialFile, projectId } = request
  const { localFiles, authEnabled } = useAuth()
  const navigate = useNavigate()
  const [file, setFile] = useState<File | null>(initialFile ?? null)
  const importNetwork = useUploadNetwork()
  const createProject = useCreateProject()

  /**
   * An upload runs for minutes, so the dialog gets out of the way at once. The
   * mutation's own callbacks report the outcome, so nothing is lost by
   * unmounting here. Without a `projectId`, a project is created first (the
   * one await in an otherwise fire-and-forget flow) and navigated to, since
   * otherwise the reader would have no way back to what they just imported into.
   */
  const start = (picked: File) => {
    // The stem names a new project the way the backend names a single-file registration's.
    // Before any project is created, so a refused file leaves no empty one behind.
    const refusal = networkRefusal(picked.name)
    if (refusal) {
      toast.error(refusal)
      return
    }
    void (async () => {
      let targetProjectId = projectId
      if (!targetProjectId) {
        try {
          const project = await createProject.mutateAsync({ name: stemOf(picked.name) })
          targetProjectId = project.id
          navigate(`/projects/${project.id}`)
        } catch {
          // The mutation's own onError already reported this. Nothing to import into.
          return
        }
      }
      importNetwork.mutate({ file: picked, projectId: targetProjectId })
      onOpenChange(false)
    })()
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (file) start(file)
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Import network</DialogTitle>
          {localFiles && (
            <DialogDescription>
              Importing copies the file into the project. To work on a file in place use Open from
              disk.
            </DialogDescription>
          )}
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <Dropzone
              accept=".nc"
              rejection={(picked) => networkRefusal(picked.name)}
              onFiles={(files) => setFile(files[0] ?? null)}
            />
            {file && <FieldDescription>Selected {file.name}.</FieldDescription>}
          </Field>
          {/* No sharing without auth. */}
          {authEnabled && (
            <p className="text-xs text-muted-foreground">
              Imported networks are private until you share them.
            </p>
          )}
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            {/* Enabled with nothing chosen, the click used to be a silent
                no-op, which reads as a broken button. */}
            <Button type="submit" className="min-w-24" disabled={!file || createProject.isPending}>
              {createProject.isPending && <Loader2 className="size-4 animate-spin" />}
              Import network
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
