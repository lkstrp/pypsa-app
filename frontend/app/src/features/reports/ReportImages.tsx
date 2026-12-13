/** A report's images: one batch mint for the whole document, shared with each image's node view. */
import type { ReactNode } from "react"
import type { Editor } from "@tiptap/core"
import { useEditorState } from "@tiptap/react"
import { workdirImagePath } from "@/lib/api/project-files"
import { useFileImages } from "@/lib/api/useFileImages"
import { ImagesContext } from "./report-images-context"

export function ReportImagesProvider({
  editor,
  projectId,
  children,
}: {
  editor: Editor
  projectId: string | undefined
  children: ReactNode
}) {
  const paths = useEditorState({
    editor,
    selector: ({ editor: e }) => {
      const found = new Set<string>()
      e.state.doc.descendants((node) => {
        const path =
          node.type.name === "image" ? workdirImagePath(String(node.attrs.src ?? "")) : null
        if (path) found.add(path)
      })
      return [...found].sort().join("\n")
    },
  })
  const images = useFileImages(projectId, paths ? paths.split("\n") : [])
  return <ImagesContext.Provider value={images}>{children}</ImagesContext.Provider>
}
