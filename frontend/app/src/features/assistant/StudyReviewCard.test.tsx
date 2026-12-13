import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import type { StudyView } from "@/lib/api/types"
import { StudyReviewCard } from "./StudyReviewCard"

const STUDY: StudyView = {
  id: "st1",
  stage: "pre-bundle",
  specs: {},
  bundle: {},
  review_current: true,
  review: {
    outcome: "reviewed",
    plain_summary: "One change cannot take effect.",
    dry_run_ok: true,
    dry_run_tail: "",
    findings: [
      {
        severity: "blocking",
        target: "solving.options.x",
        problem: "The key is not read by the workflow.",
        evidence: "config/default.yaml:12",
        fix: {
          file: "config.yaml",
          key: "solving.options.x",
          old_value: "1",
          new_value: "2",
          why: "the rule reads it",
        },
      },
      {
        severity: "advisory",
        target: "frame",
        problem: "Horizon is short.",
        evidence: "card-7",
        fix: null,
      },
    ],
  },
}

describe("StudyReviewCard", () => {
  beforeEach(() => localStorage.clear())

  it("renders the summary and each finding", () => {
    render(<StudyReviewCard study={STUDY} />)
    expect(screen.getByText("One change cannot take effect.")).toBeInTheDocument()
    expect(screen.getByText("Blocking")).toBeInTheDocument()
    expect(screen.getByText("Advisory")).toBeInTheDocument()
    expect(screen.getAllByText("solving.options.x").length).toBeGreaterThan(0)
    expect(screen.getByText("The key is not read by the workflow.")).toBeInTheDocument()
    expect(screen.getByText("config/default.yaml:12")).toBeInTheDocument()
    expect(screen.getByText(/the rule reads it/)).toBeInTheDocument()
    expect(screen.getByText(/dry run passed/i)).toBeInTheDocument()
    expect(screen.queryByText("Stale")).not.toBeInTheDocument()
  })

  it("marks a review of an earlier bundle as stale", () => {
    render(<StudyReviewCard study={{ ...STUDY, review_current: false }} />)
    expect(screen.getByText("Stale")).toBeInTheDocument()
  })

  it("shows a failed dry run", () => {
    const review = { ...STUDY.review!, dry_run_ok: false }
    render(<StudyReviewCard study={{ ...STUDY, review }} />)
    expect(screen.getByText(/dry run failed/i)).toBeInTheDocument()
  })

  it("renders nothing without a review", () => {
    const { container } = render(<StudyReviewCard study={{ ...STUDY, review: null }} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("renders nothing without a study", () => {
    const { container } = render(<StudyReviewCard study={null} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("closes on dismiss and stays closed for the same review", () => {
    const { container, unmount } = render(<StudyReviewCard study={STUDY} />)
    fireEvent.click(screen.getByRole("button", { name: "Dismiss review" }))
    expect(container).toBeEmptyDOMElement()
    unmount()

    const again = render(<StudyReviewCard study={STUDY} />)
    expect(again.container).toBeEmptyDOMElement()
  })

  it("shows the next review of a study after an earlier one was dismissed", () => {
    const { rerender } = render(<StudyReviewCard study={STUDY} />)
    fireEvent.click(screen.getByRole("button", { name: "Dismiss review" }))

    const review = { ...STUDY.review!, plain_summary: "Every change takes effect.", findings: [] }
    rerender(<StudyReviewCard study={{ ...STUDY, review }} />)
    expect(screen.getByText("Every change takes effect.")).toBeInTheDocument()
  })

  it("shows a replaced review whose findings changed under the same summary and count", () => {
    const { rerender } = render(<StudyReviewCard study={STUDY} />)
    fireEvent.click(screen.getByRole("button", { name: "Dismiss review" }))

    const findings = STUDY.review!.findings!.map((f) => ({ ...f, severity: "blocking" as const }))
    rerender(<StudyReviewCard study={{ ...STUDY, review: { ...STUDY.review!, findings } }} />)
    expect(screen.getByText("One change cannot take effect.")).toBeInTheDocument()
  })

  it("keeps another study's review when one is dismissed", () => {
    const { rerender } = render(<StudyReviewCard study={STUDY} />)
    fireEvent.click(screen.getByRole("button", { name: "Dismiss review" }))

    rerender(<StudyReviewCard study={{ ...STUDY, id: "st2" }} />)
    expect(screen.getByText("One change cannot take effect.")).toBeInTheDocument()
  })
})
