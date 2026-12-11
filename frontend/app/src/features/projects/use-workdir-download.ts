import { useCallback, useRef, useState } from "react"
import { useRefetchWorkdirDir } from "@/lib/api/queries"
import {
  checkWorkdirDownload,
  isGone,
  startBrowserDownload,
  workdirDownloadHref,
} from "@/lib/api/workdir-download"
import type { Answer } from "./WorkdirTree"

/** Asks the download door for a workdir path, starts the download when it agrees and
 * otherwise keeps its answer, refetching the folder when the path is gone. */
export function useWorkdirDownload(projectId: string | undefined) {
  const [answer, setAnswer] = useState<Answer | null>(null)
  const refetchDir = useRefetchWorkdirDir(projectId)
  // Each download bumps this, so a slower earlier check never lands its answer.
  const latest = useRef(0)

  const download = useCallback(
    async (path: string) => {
      if (!projectId) return
      const ticket = ++latest.current
      setAnswer(null)
      const result = await checkWorkdirDownload(projectId, path).catch(
        (): Awaited<ReturnType<typeof checkWorkdirDownload>> => ({
          ok: false,
          status: 0,
          body: { detail: "Download failed. Try again.", state: "error" },
        }),
      )
      if (ticket !== latest.current) return
      if (result.ok) {
        startBrowserDownload(workdirDownloadHref(projectId, path))
        return
      }
      setAnswer({ path, body: result.body })
      if (isGone(result.body)) void refetchDir(path.split("/").slice(0, -1).join("/"))
    },
    [projectId, refetchDir],
  )

  return { answer, setAnswer, download }
}
