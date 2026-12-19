import { useQueryClient } from "@tanstack/react-query"
import { useMemo, type ReactNode } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { UnseenDot } from "@/components/unseen-dot"
import { Row } from "@/components/list-rows"
import { RunStatusDot } from "@/components/run-status"
import { LIBRARY_KINDS } from "@/features/library"
import { isTerminalRun, useProject, useProjectRuns } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { runLabel } from "@/lib/run-label"
import { runStatusLabel } from "@/lib/run-status"
import { useAuth } from "@/lib/stores/auth"
import {
  kindOf,
  openTab,
  tabKey,
  unseenLabels,
  useOpenDescriptors,
  useRecentSurfaces,
  useRenameStore,
  useUnseenMap,
  type RowMenuItem,
  type TabDescriptor,
} from "@/workspace"
import { TopicStarters } from "./TopicStarters"

/** A surface as a row: its kind's icon and name. */
function EntryRow({ desc, trailing }: { desc: TabDescriptor; trailing?: ReactNode }) {
  const kind = kindOf(desc)
  const name = kind.useName(desc)
  return (
    <Row
      onClick={() => openTab(desc)}
      icon={<kind.Icon className="size-4" />}
      label={name ?? kind.id}
      trailing={trailing}
    />
  )
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-1">
      <h2 className="px-5 text-xs font-medium text-muted-foreground">{title}</h2>
      {children}
    </section>
  )
}

/** Recent surfaces that are off the stage and still in the project's library. */
function LeftOff({ projectId, onStage }: { projectId: string; onStage: readonly TabDescriptor[] }) {
  const recents = useRecentSurfaces()
  // Fixed loop over a static table, so hook order is stable.
  const lists = LIBRARY_KINDS.map((kind) => ({
    kind,
    list: kind.explorer!.useList(projectId),
  }))
  /** A library kind's surface its loaded list no longer holds, say a deleted report. */
  const gone = (desc: TabDescriptor) => {
    const entry = lists.find((l) => l.kind.id === desc.kind)
    const items = entry?.list.items
    if (!entry || !items || entry.list.unavailable) return false
    const key = tabKey(desc)
    return !items.some((i) => tabKey(entry.kind.explorer!.rowOf(i, projectId).desc) === key)
  }

  const stageKeys = new Set(onStage.map(tabKey))
  const left = recents.filter((d) => d.kind !== "home" && !stageKeys.has(tabKey(d)) && !gone(d))
  if (left.length === 0) return null
  return (
    <Block title="Where you left off">
      {left.map((d) => (
        <EntryRow key={tabKey(d)} desc={d} />
      ))}
    </Block>
  )
}

/** The newest run of each config, when it failed. */
function failedLatest<R extends { configfile?: string | null; workflow: string; status: string }>(
  runs: readonly R[],
): R[] {
  const seen = new Set<string>()
  return runs.filter((r) => {
    const key = r.configfile ?? r.workflow
    if (seen.has(key)) return false
    seen.add(key)
    return r.status === "FAILED" || r.status === "CRASHED"
  })
}

/** What to do next in the project: what needs attention, where the user left off, and ways to start. */
export function HomeSurface({ projectId }: { projectId: string }) {
  const { runsEnabled } = useAuth()
  const { data: runData } = useProjectRuns(projectId, { enabled: runsEnabled })
  const { data: project } = useProject(projectId)
  const queryClient = useQueryClient()
  const startRename = useRenameStore((s) => s.startRename)
  const onStage = useOpenDescriptors()
  const unseenMap = useUnseenMap()

  const runs = useMemo(() => runData?.data ?? [], [runData])
  const failed = failedLatest(runs)
  const running = runs.filter((r) => !isTerminalRun(r.status))
  const unseen = onStage.flatMap((desc) => {
    const labels = unseenLabels(desc, unseenMap[tabKey(desc)] ?? [])
    return labels.length ? [{ desc, labels }] : []
  })

  const ctx = {
    projectId,
    canEdit: !!project && canEdit(project.effective_role),
    open: openTab,
    startRename,
    queryClient,
  }
  const starters: RowMenuItem[] = LIBRARY_KINDS.flatMap((k) => k.explorer!.categoryActions(ctx))

  const runRow = (r: (typeof runs)[number]) => {
    const desc: TabDescriptor = { kind: "run", runId: r.id, projectId }
    return (
      <Row
        key={`run-${r.id}`}
        onClick={() => openTab(desc)}
        icon={<RunStatusDot status={r.status} cancelling={r.cancelling} />}
        label={runLabel(r.configfile, r.workflow)}
        subtitle={runStatusLabel(r.status, r.cancelling)}
      />
    )
  }

  const needs = failed.length + unseen.length + running.length > 0

  return (
    <div className="h-full min-h-0 overflow-y-auto p-4">
      <div className="mx-auto flex flex-col gap-5 wide:max-w-205">
        {needs && (
          <Block title="Needs you">
            {failed.map(runRow)}
            {unseen.map(({ desc, labels }) => (
              <EntryRow
                key={tabKey(desc)}
                desc={desc}
                trailing={labels.map((l) => (
                  <UnseenDot key={l} label={l} />
                ))}
              />
            ))}
            {running.map(runRow)}
          </Block>
        )}
        {/* A failed library read costs only this block, not the whole of Home. */}
        <QueryBoundary resetKey={projectId}>
          <LeftOff projectId={projectId} onStage={onStage} />
        </QueryBoundary>
        {starters.length > 0 && (
          <section role="group" aria-labelledby="home-starters" className="flex flex-col gap-1">
            <h2 id="home-starters" className="px-5 text-xs font-medium text-muted-foreground">
              Starters
            </h2>
            {starters.map((a) => (
              <Row
                key={a.label}
                onClick={a.onSelect}
                icon={<a.icon className="size-4" />}
                label={a.label}
              />
            ))}
          </section>
        )}
        <QueryBoundary resetKey={projectId}>
          <TopicStarters projectId={projectId} />
        </QueryBoundary>
      </div>
    </div>
  )
}
