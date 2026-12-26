/**
 * The file itself, where its board has nothing.
 * File content is untrusted: so text renders as text and an svg only through `<img>`.
 */
import { useState } from "react"
import { Spinner } from "@/components/ui/spinner"
import { fileHref } from "@/lib/api/project-files"
import { useFileHead } from "@/lib/api/queries"
import { baseName, extensionOf } from "@/lib/file-kind"
import { formatBytes } from "@/lib/format"

const IMAGE = new Set(["png", "jpg", "jpeg", "gif", "webp", "svg"])
const TEXT = new Set("yaml yml json geojson toml txt md csv tsv log py smk sh".split(" "))
const TEXT_LIMIT = 100 * 1024

interface Props {
  projectId: string
  path: string
  size: number | null
}

/** `revision` changes whenever the file's content may have. */
type ImageProps = Omit<Props, "size"> & { revision: string }

function Failed({ children }: { children: string }) {
  return (
    <p role="alert" className="px-3 py-4 text-sm text-destructive">
      {children}
    </p>
  )
}

function FileImage({ projectId, path, revision }: ImageProps) {
  const [failedSrc, setFailedSrc] = useState<string>()
  const src = fileHref(projectId, path, { as: "inline", rev: revision })
  if (failedSrc === src) return <Failed>The image could not be loaded.</Failed>
  return (
    <div className="px-3 py-4">
      <img
        src={src}
        alt={baseName(path)}
        className="max-w-full"
        onError={() => setFailedSrc(src)}
      />
    </div>
  )
}

function FileText({ projectId, path, size }: Props) {
  const { data, isError } = useFileHead(projectId, path, TEXT_LIMIT, {
    throwOnError: false,
  })
  if (isError && !data) return <Failed>The file could not be read.</Failed>
  if (!data) return <Spinner className="mx-3 my-4" />
  return (
    <div className="flex flex-col gap-3 px-3 py-4">
      {data.cut && (
        <p className="text-xs text-muted-foreground">
          Showing the first 100 KB of {formatBytes(size)}.
        </p>
      )}
      <pre className="overflow-x-auto font-mono text-xs">{data.text}</pre>
    </div>
  )
}

export function FileContent({
  reasons,
  revision,
  ...file
}: Props & { revision: string; reasons: string[] }) {
  const extension = extensionOf(file.path)
  if (IMAGE.has(extension)) return <FileImage {...file} revision={revision} />
  if (TEXT.has(extension)) return <FileText {...file} />
  return (
    <div className="flex flex-col gap-3 px-3 py-4 text-sm text-muted-foreground">
      {reasons.map((reason) => (
        <p key={reason}>{reason}</p>
      ))}
    </div>
  )
}
