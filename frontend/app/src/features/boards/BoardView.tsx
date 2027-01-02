/**
 * A scope's board: its figures in order, the hidden line, and the pending, error and empty states.
 * It owns its scroll, as every section of a tab pane does.
 */
import { useEffect, useRef, useState, type ReactNode } from "react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { MissingFigure, PrintButton, type AdjustTarget } from "@/features/charts"
import { isNotFound } from "@/lib/api/errors"
import {
  isConverting,
  useBoard,
  useProject,
  useRemoveBoardEntry,
  useRestoreBoardEntry,
} from "@/lib/api/queries"
import type { Board, ScopeKind } from "@/lib/api/types"
import { canEdit } from "@/lib/roles"
import { Spinner } from "@/components/ui/spinner"
import { PaneSkeleton, tabHref, Toolbar, useItemFocus } from "@/workspace"
import { BoardFigure } from "./BoardFigure"
import { HiddenLine } from "./HiddenLine"

const RING_MS = 2000

/** The address kind each board's places are under. */
const SURFACE: Record<ScopeKind, string> = {
  results: "network",
  inputs: "inputs",
  compare: "run",
  figure: "file",
}

const COMPARE_FEW = "Needs two solved scenarios or horizons."

const SKIP_TEXT: Record<NonNullable<Board["skipped"][number]["skipped"]>, string> = {
  UNSOLVED: "The network is not solved yet.",
  NO_ELECTRICITY: "It has no electricity buses.",
  NO_LOAD: "It has no loads.",
  NO_WEEK: "It has no full week of snapshots.",
  NO_EMISSIONS: "It has no emissions.",
  NO_STORAGE: "It has no storage.",
  NO_GENERATOR: "It has no generators.",
  ONE_TOTAL: "Every value is a single total.",
  TOO_MANY_PERIODS: "It has too many investment periods.",
  NO_TIME_AXIS: "It has no time axis.",
  NOT_FLAT: "It is multi-period or stochastic.",
  TOO_MANY_SNAPSHOTS: "It has too many snapshots; set a window.",
  FEW_MEMBERS: "The run has fewer than two solved scenarios or horizons.",
  TOO_MANY_MEMBERS: "The run has more than twelve networks.",
  STOCHASTIC: "A member is a stochastic network.",
  NO_FILE: "Its input files are not in the project.",
  NO_READER: "The app has no chart for this kind of file.",
  UNREADABLE: "The file could not be read.",
  TOO_LARGE: "The file is too large to draw by default.",
  NOTHING_TO_DRAW: "It holds nothing the app can draw by default.",
}

/** The skip reasons in words, the unsolved one first, each once. */
function skipReasons(skipped: Board["skipped"]): string[] {
  const reasons = [...new Set(skipped.map((s) => s.skipped).filter((r) => r != null))]
  reasons.sort((a, b) => Number(b === "UNSOLVED") - Number(a === "UNSOLVED"))
  return reasons.map((r) => SKIP_TEXT[r])
}

/** The figure's element on this board; another board on screen may show the same entry id. */
function figureElement(root: HTMLElement | null, entryId: string): Element | undefined {
  return Array.from(root?.querySelectorAll("section[id]") ?? []).find(
    (el) => el.id === `board-${entryId}`,
  )
}

export function BoardView({
  projectId,
  kind,
  scopeId,
  renderAdjust,
  renderExtra,
  refetchInterval,
  notFound,
  empty,
}: {
  projectId: string
  kind: ScopeKind
  scopeId: string
  /** Fills each figure's Adjust slot, given what it targets. */
  renderAdjust?: (target: AdjustTarget) => ReactNode
  /** Fills each figure's pill extra slot, given the chart's address, or the slot's while it has none. */
  renderExtra?: (address: string) => ReactNode
  /** Polls the board at this interval, for a run that is still live. */
  refetchInterval?: number | false
  /** Shown in place of the load error when the board answers 404. */
  notFound?: ReactNode
  /** Shown for a board with no figures, hidden ones or missing ones, given the skip reasons. */
  empty?: (reasons: string[]) => ReactNode
}) {
  const {
    data: board,
    error,
    isPending,
    refetch,
  } = useBoard(projectId, kind, scopeId, {
    throwOnError: false,
    refetchInterval,
  })
  // A refetch without data resets the query to pending, so the last refusal is kept here.
  const scope = `${projectId}/${kind}/${scopeId}`
  // A converting network takes down the board drawn from its old file too.
  const answer = isConverting(error) ? "converting" : !board && isNotFound(error) ? "missing" : null
  const [last, setLast] = useState<{ scope: string; answer: typeof answer } | null>(null)
  useEffect(() => {
    if (!isPending) setLast({ scope, answer })
  }, [isPending, answer, scope])
  const refusal = isPending && last?.scope === scope ? last.answer : answer
  const { data: project } = useProject(projectId)
  const editable = !!project && canEdit(project.effective_role)
  const remove = useRemoveBoardEntry(projectId, kind, scopeId)
  const restore = useRestoreBoardEntry(projectId, kind, scopeId)

  const scroller = useRef<HTMLDivElement>(null)
  const { wanted, item, consume, setItem } = useItemFocus(kind)
  const [ringed, setRinged] = useState<string | null>(null)
  const refetched = useRef<{ item: string } | null>(null)
  /** The item the one refetch has answered for. */
  const [checked, setChecked] = useState<string | null>(null)

  useEffect(() => {
    if (!wanted || !board) return
    const el = figureElement(scroller.current, wanted)
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" })
      setRinged(wanted)
      refetched.current = null
      setChecked(null)
      consume()
    } else if (refetched.current?.item !== wanted) {
      const request = { item: wanted }
      refetched.current = request
      setChecked(null)
      void refetch().then(({ isError }) => {
        if (refetched.current !== request) return
        // A failed refetch says nothing about the figure: the next board read tries again.
        if (isError) refetched.current = null
        else setChecked(wanted)
      })
    } else if (checked === wanted) {
      refetched.current = null
      setChecked(null)
      consume()
      setItem(null)
    }
  }, [wanted, board, checked, refetch, consume, setItem])

  useEffect(() => {
    if (!ringed) return
    const timer = setTimeout(() => setRinged(null), RING_MS)
    return () => clearTimeout(timer)
  }, [ringed])

  // The figures above the target grow as their charts compile, after the smooth
  // scroll has started and been clamped to the shorter page. Realign on each
  // growth while the ring shows, unless the user scrolls.
  useEffect(() => {
    const root = scroller.current
    if (!ringed || !root || typeof ResizeObserver === "undefined") return
    const realign = () =>
      figureElement(root, ringed)?.scrollIntoView({ behavior: "auto", block: "start" })
    // The first delivery follows observe() without any growth.
    let started = false
    const observer = new ResizeObserver(() => {
      if (started) realign()
      started = true
    })
    for (const child of Array.from(root.children)) observer.observe(child)
    const stop = () => observer.disconnect()
    root.addEventListener("wheel", stop, { passive: true })
    root.addEventListener("touchstart", stop, { passive: true })
    // A scrollbar drag fires no wheel or touch event.
    root.addEventListener("pointerdown", stop)
    root.addEventListener("keydown", stop)
    return () => {
      stop()
      root.removeEventListener("wheel", stop)
      root.removeEventListener("touchstart", stop)
      root.removeEventListener("pointerdown", stop)
      root.removeEventListener("keydown", stop)
    }
  }, [ringed])

  if (notFound !== undefined && refusal === "missing") return notFound
  if (refusal === "converting") {
    return (
      <div className="px-3 py-4">
        <Empty role="status">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Spinner delay={0} className="[&_svg]:size-3.5" />
            </EmptyMedia>
            <EmptyTitle>Converting…</EmptyTitle>
            <EmptyDescription>The figures appear once it is done.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      </div>
    )
  }
  if (isPending) return <PaneSkeleton />
  if (!board) {
    return (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>The figures could not be loaded</EmptyTitle>
          <EmptyDescription>{error?.message}</EmptyDescription>
        </EmptyHeader>
        <Button type="button" variant="outline" onClick={() => void refetch()}>
          Retry
        </Button>
      </Empty>
    )
  }

  const hidden = (
    <HiddenLine hidden={board.hidden} onRestore={editable ? (s) => restore.mutate(s) : undefined} />
  )

  const placeOf = ({ entry_id }: Board["figures"][number]) => {
    const { scope_kind: of, scope_id: id } = board
    return `${SURFACE[of]}:${id}#${of}/${entry_id}`
  }
  const adjust = (figure: Board["figures"][number]) => {
    const place = placeOf(figure)
    return renderAdjust?.({ address: place, place, title: figure.title })
  }

  if (board.figures.length === 0 && board.missing.length === 0) {
    const reasons = skipReasons(board.skipped)
    if (empty && board.hidden.length === 0) {
      return <div className="h-full overflow-y-auto">{empty(reasons)}</div>
    }
    const fewMembers = kind === "compare" && board.skipped.some((s) => s.skipped === "FEW_MEMBERS")
    const mapHref =
      kind === "results"
        ? tabHref({ kind: "network", path: scopeId, projectId }, { section: "map" })
        : null
    return (
      <div className="h-full overflow-y-auto">
        <div className="flex flex-col gap-4 px-3 py-4">
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No figures yet</EmptyTitle>
              <EmptyDescription>
                {reasons.length === 0
                  ? "Nothing to show."
                  : fewMembers
                    ? COMPARE_FEW
                    : reasons.length === 1
                      ? reasons[0]
                      : kind === "compare"
                        ? "Nothing could be drawn for this comparison:"
                        : kind === "inputs"
                          ? "Nothing could be drawn for this run:"
                          : kind === "figure"
                            ? "Nothing could be drawn for this file:"
                            : "Nothing could be drawn for this network:"}
              </EmptyDescription>
            </EmptyHeader>
            {(reasons.length > 1 || mapHref) && (
              <EmptyContent>
                {reasons.length > 1 && (
                  <ul className="list-disc pl-5 text-left text-sm text-muted-foreground">
                    {reasons.map((r) => (
                      <li key={r}>{r}</li>
                    ))}
                  </ul>
                )}
                {mapHref && (
                  <Button
                    variant="outline"
                    className="max-md:min-h-11"
                    render={<Link to={mapHref} />}
                  >
                    Open map
                  </Button>
                )}
              </EmptyContent>
            )}
          </Empty>
          {hidden}
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col print:h-auto">
      <Toolbar end={<PrintButton />} />
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto">
        <div className="flex flex-col gap-6 px-3 py-4">
          {board.figures.map((figure) => (
            <BoardFigure
              key={figure.entry_id}
              projectId={projectId}
              version={board.version}
              figure={figure}
              ringed={ringed === figure.entry_id}
              adjust={editable ? adjust(figure) : undefined}
              extra={renderExtra?.(figure.document?.address ?? placeOf(figure))}
              onFullscreen={() => setItem(figure.entry_id)}
              onRemove={
                editable
                  ? () => {
                      if (item === figure.entry_id) setItem(null)
                      remove.mutate(figure.entry_id)
                    }
                  : undefined
              }
            />
          ))}
          {/* Inset like the figures it is listed with. */}
          {board.missing.map((id) => (
            <div key={id} className="p-2">
              <MissingFigure
                reason="The chart shown here was deleted."
                onRemove={editable ? () => remove.mutate(id) : undefined}
              />
            </div>
          ))}
          {kind === "inputs" && board.skipped.length > 0 && (
            <p className="px-2 text-xs text-muted-foreground">
              Not drawn, as their files are not in the project:{" "}
              {board.skipped.map((s) => s.title).join(", ")}.
            </p>
          )}
          {hidden}
        </div>
      </div>
    </div>
  )
}
