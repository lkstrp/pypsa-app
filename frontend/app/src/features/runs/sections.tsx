/**
 * The run tab's sections, each a thin adapter from the
 * tab's entity (the run RunPage fetches and keeps polling while live) and the
 * tab's own state onto a section body's props.
 */
import { useEffect, useRef, type ReactNode } from "react"
import { useQueryClient, useQueryErrorResetBoundary } from "@tanstack/react-query"
import type { RunResponse } from "@/lib/api/types"
import { isRequestFailure } from "@/lib/api/errors"
import { boardKeys, isTerminalRun, useProject } from "@/lib/api/queries"
import { AddToReportMenu, AdjustInChat } from "@/features/assistant"
import { ErrorBoundary, ErrorDisclosure } from "@/components/ErrorBoundary"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { BoardView } from "@/features/boards"
import { InputsBoard } from "@/features/inputs"
import { useScratch, useTabEntry, useTabField } from "@/workspace"
import { ConfigTab } from "./detail/ConfigTab"
import { ExecutionTab } from "./detail/ExecutionTab"
import { OutputsTab } from "./detail/OutputsTab"
import { OverviewTab } from "./detail/OverviewTab"

/**
 * Keeps a render crash inside its section. A failed request is thrown on to the pane, which
 * shows the run as missing or offers the retry.
 */
function SectionBoundary({ runId, children }: { runId: string; children: ReactNode }) {
  // The pane's own reset, so its retry reaches the reads in here.
  const { reset } = useQueryErrorResetBoundary()
  return (
    <ErrorBoundary
      resetKey={runId}
      fallback={(error, resetBoundary) => {
        if (isRequestFailure(error)) throw error
        return (
          <ErrorDisclosure
            error={error}
            reset={() => {
              reset()
              resetBoundary()
            }}
          />
        )
      }}
    >
      {children}
    </ErrorBoundary>
  )
}

// Hooks sit in the body so the boundary catches a throw from guest-written run events.
export function OverviewSection({ entity: run }: { entity: RunResponse }) {
  return (
    <SectionBoundary runId={run.id}>
      <OverviewBody run={run} />
    </SectionBoundary>
  )
}

function OverviewBody({ run }: { run: RunResponse }) {
  // For the role line, which names the project the role comes from.
  const { data: project } = useProject(run.project_id)
  const { setFields } = useTabEntry()
  const [, setExecution] = useScratch("execution")
  return (
    <OverviewTab
      run={run}
      projectName={project?.name}
      onOpenSection={() => {
        // Open the failed job's log in the sheet, else the whole console.
        if (run.failed_job) {
          setExecution({ sheet: "log", row: "" })
          setFields({
            section: "execution",
            job: String(run.failed_job.snakemake_job_id),
          })
        } else {
          setExecution({ console: "open", sheet: "", row: "" })
          setFields({ section: "execution", job: "" })
        }
      }}
      onShowJob={(snakemakeJobId) => {
        setExecution({ sheet: "", row: "" })
        setFields({ section: "execution", job: String(snakemakeJobId) })
      }}
    />
  )
}

export function ExecutionSection({ entity: run }: { entity: RunResponse }) {
  return (
    <SectionBoundary runId={run.id}>
      <ExecutionBody run={run} />
    </SectionBoundary>
  )
}

function ExecutionBody({ run }: { run: RunResponse }) {
  const [job, setJob] = useTabField("job")
  const [state, setState] = useScratch("execution")
  return <ExecutionTab run={run} job={job} onJob={setJob} state={state} onChange={setState} />
}

export function OutputsSection({ entity: run }: { entity: RunResponse }) {
  return (
    <SectionBoundary runId={run.id}>
      <OutputsBody run={run} />
    </SectionBoundary>
  )
}

function OutputsBody({ run }: { run: RunResponse }) {
  const { setFields } = useTabEntry()
  const [, setExecution] = useScratch("execution")
  return (
    <OutputsTab
      projectId={run.project_id}
      runId={run.id}
      live={!isTerminalRun(run.status)}
      delivery={run.delivery}
      onOpenJob={(snakemakeJobId) => {
        setExecution({ sheet: "summary", row: "" })
        setFields({ section: "execution", job: String(snakemakeJobId) })
      }}
    />
  )
}

export function ConfigSection({ entity: run }: { entity: RunResponse }) {
  return <ConfigTab runId={run.id} projectId={run.project_id} />
}

const BOARD_POLL_MS = 5000

/** Polling stops at terminal, but the run's outputs land after that: one last board read. */
function useInvalidateBoardsOnTerminal(run: RunResponse) {
  const queryClient = useQueryClient()
  const terminal = isTerminalRun(run.status)
  const wasTerminal = useRef(terminal)
  useEffect(() => {
    if (terminal && !wasTerminal.current) {
      void queryClient.invalidateQueries({
        queryKey: boardKeys.all(run.project_id),
      })
    }
    wasTerminal.current = terminal
  }, [terminal, queryClient, run.project_id])
  return terminal
}

const NO_FOLDER = "This run has no run folder of its own."
// The board answers 404 for a folder that holds no input file and no network yet.
const NO_INPUTS_YET = "The run has written no input files yet."

function NoInputs({ reason }: { reason: string }) {
  return (
    <Empty>
      <EmptyHeader>
        <EmptyTitle>No input figures</EmptyTitle>
        <EmptyDescription>{reason}</EmptyDescription>
      </EmptyHeader>
    </Empty>
  )
}

export function InputsSection({ entity: run }: { entity: RunResponse }) {
  const terminal = useInvalidateBoardsOnTerminal(run)
  if (!run.run_folder) return <NoInputs reason={NO_FOLDER} />
  return (
    <InputsBoard
      projectId={run.project_id}
      folder={run.run_folder}
      refetchInterval={terminal ? false : BOARD_POLL_MS}
      notFound={<NoInputs reason={NO_INPUTS_YET} />}
    />
  )
}

export function CompareSection({ entity: run }: { entity: RunResponse }) {
  useInvalidateBoardsOnTerminal(run)
  return (
    <BoardView
      projectId={run.project_id}
      kind="compare"
      scopeId={run.id}
      renderAdjust={(target) => <AdjustInChat projectId={run.project_id} target={target} />}
      renderExtra={(address) => <AddToReportMenu projectId={run.project_id} address={address} />}
    />
  )
}
