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
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import { toast, useCreateProject, useUploadNetwork } from "@/lib/api/queries"
import { networkRefusal } from "@/lib/network-format"
import { stemOf } from "@/lib/stem"
import { useAuth } from "@/lib/stores/auth"
import type { DialogProps } from "@/lib/stores/dialogs"

/** A file's name, or the decoded last segment of a URL's path, `undefined` when there is none. */
function pickedName(source: { file: File } | { url: string }): string | undefined {
  if ("file" in source) return source.file.name
  let segment: string | undefined
  try {
    segment = new URL(source.url).pathname.replace(/\/+$/, "").split("/").pop()
  } catch {
    return undefined
  }
  if (!segment) return undefined
  try {
    return decodeURIComponent(segment)
  } catch {
    // A stray `%` is no escape, and the name still has to be checked.
    return segment
  }
}

/**
 * `initialFile` preloads the dropzone's pick, which is what a drop onto the list starts.
 * `projectId` files the new network under that project when opened inside a
 * workspace. Without one, the dialog creates a project of its own, named
 * after the picked file or URL's stem, and imports into that instead.
 */
export function UploadNetworkDialog({ request, onOpenChange }: DialogProps<"upload-network">) {
  const { file: initialFile, projectId } = request
  const { localFiles, authEnabled } = useAuth()
  const navigate = useNavigate()
  const [url, setUrl] = useState("")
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
  const start = (source: { file: File } | { url: string }) => {
    // The stem names a new project the way the backend names a single-file registration's.
    const name = pickedName(source)
    // Before any project is created, so a refused file leaves no empty one behind.
    const refusal = name && networkRefusal(name)
    if (refusal) {
      toast.error(refusal)
      return
    }
    void (async () => {
      let targetProjectId = projectId
      if (!targetProjectId) {
        try {
          const project = await createProject.mutateAsync({ name: name ? stemOf(name) : undefined })
          targetProjectId = project.id
          navigate(`/projects/${project.id}`)
        } catch {
          // The mutation's own onError already reported this. Nothing to import into.
          return
        }
      }
      importNetwork.mutate({ ...source, projectId: targetProjectId })
      onOpenChange(false)
    })()
  }

  // One form, two sources, and picking either clears the other.
  const source = file ? { file } : url.trim() ? { url: url.trim() } : null
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (source) start(source)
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
              onFiles={(files) => {
                setFile(files[0] ?? null)
                setUrl("")
              }}
            />
            {file && <FieldDescription>Selected {file.name}.</FieldDescription>}
          </Field>
          <div className="flex items-center gap-3 text-xs text-muted-foreground">
            <Separator className="flex-1" />
            or
            <Separator className="flex-1" />
          </div>
          <Field>
            <FieldLabel htmlFor="nc-url">URL to network file</FieldLabel>
            <Input
              id="nc-url"
              type="url"
              placeholder="https://example.org/network.nc"
              value={url}
              onChange={(e) => {
                setUrl(e.target.value)
                if (e.target.value) setFile(null)
              }}
            />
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
            <Button
              type="submit"
              className="min-w-24"
              disabled={!source || createProject.isPending}
            >
              {createProject.isPending && <Loader2 className="size-4 animate-spin" />}
              Import network
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
