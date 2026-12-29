/** The overview tab: a skeleton until the jobs list resolves. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { RUN_ID, http, loaded, setup, installRunPageLifecycle } from "../RunPage.test.fixtures"

installRunPageLifecycle()

describe("RunPage overview tab", () => {
  it("shows a skeleton until the jobs list resolves", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, async () => {
      await gate
      return { jobs: [], rules: [], rulegraph: null }
    })

    await loaded()
    await waitFor(() => expect(document.querySelector('[data-slot="skeleton"]')).not.toBeNull())
    expect(screen.queryByText("pypsa-eur")).not.toBeInTheDocument()

    release()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(document.querySelector('[data-slot="skeleton"]')).toBeNull()
  })

  it("says nothing to do for an up-to-date run", async () => {
    setup({
      runOverrides: {
        status: "COMPLETED",
        work: { up_to_date: true, jobs_computed: 0, cache_hits: 0 },
      },
    })
    await loaded()
    expect(await screen.findByText("Nothing to do: all targets up to date")).toBeInTheDocument()
  })

  it("counts computed jobs and cache hits", async () => {
    setup({
      runOverrides: {
        status: "COMPLETED",
        work: { up_to_date: false, jobs_computed: 3, cache_hits: 2 },
      },
    })
    await loaded()
    expect(await screen.findByText("3 computed, 2 from cache")).toBeInTheDocument()
    expect(screen.queryByText(/Nothing to do/)).not.toBeInTheDocument()
  })

  it("shows the unpublished badge only for a pending delivery", async () => {
    setup({ runOverrides: { status: "COMPLETED", delivery: "pending" } })
    await loaded()
    expect(await screen.findByText("outputs not yet published")).toBeInTheDocument()
  })

  it.each(["done", "none"] as const)("hides the unpublished badge for delivery %s", async (v) => {
    setup({ runOverrides: { status: "COMPLETED", delivery: v } })
    await loaded()
    await screen.findByText("pypsa-eur")
    expect(screen.queryByText("outputs not yet published")).not.toBeInTheDocument()
  })

  it("lists the paths the run and the project both changed", async () => {
    setup({
      runOverrides: { status: "COMPLETED", publish_conflicts: ["results/a.csv", "config/b.yaml"] },
    })
    await loaded()
    expect(
      await screen.findByText(/link whose target the merge removed was dropped/i),
    ).toBeInTheDocument()
    expect(screen.getByText("results/a.csv")).toBeInTheDocument()
    expect(screen.getByText("config/b.yaml")).toBeInTheDocument()
  })

  it.each([[[]], [null]])("shows no conflict notice for %j", async (publish_conflicts) => {
    setup({ runOverrides: { status: "COMPLETED", publish_conflicts } })
    await loaded()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(
      screen.queryByText(/link whose target the merge removed was dropped/i),
    ).not.toBeInTheDocument()
  })

  it("lists the files that were not applied", async () => {
    setup({
      runOverrides: { status: "COMPLETED", files_not_applied: ["results/a.csv", "config/b.yaml"] },
    })
    await loaded()
    expect(await screen.findByText("Files not applied")).toBeInTheDocument()
    expect(
      screen.getByText(
        "These files changed in your folder while the run was going, so your version was kept. The run's version stays on the cluster until the next run.",
      ),
    ).toBeInTheDocument()
    expect(screen.getByText("results/a.csv")).toBeInTheDocument()
    expect(screen.getByText("config/b.yaml")).toBeInTheDocument()
  })

  it.each([[[]], [null]])("shows no files-not-applied list for %j", async (files_not_applied) => {
    setup({ runOverrides: { status: "COMPLETED", files_not_applied } })
    await loaded()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.queryByText("Files not applied")).not.toBeInTheDocument()
  })

  const paths = (n: number) => Array.from({ length: n }, (_, i) => `results/file-${i + 1}.csv`)

  it("shows five paths without a toggle", async () => {
    setup({ runOverrides: { status: "COMPLETED", files_not_applied: paths(5) } })
    await loaded()
    expect(await screen.findAllByRole("listitem")).toHaveLength(5)
    expect(screen.getByText("5")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /more file/ })).not.toBeInTheDocument()
  })

  it.each([
    [6, "Show 1 more file"],
    [12, "Show 7 more files"],
  ])("folds %i paths after the first five", async (total, trigger) => {
    setup({ runOverrides: { status: "COMPLETED", files_not_applied: paths(total) } })
    await loaded()
    expect(await screen.findByText(String(total))).toBeInTheDocument()
    expect(screen.getByText("results/file-5.csv")).toBeInTheDocument()
    expect(screen.queryByText("results/file-6.csv")).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: trigger }))
    expect(await screen.findByText(`results/file-${total}.csv`)).toBeInTheDocument()
    expect(screen.getAllByRole("listitem")).toHaveLength(total)

    await userEvent.click(screen.getByRole("button", { name: "Show fewer files" }))
    expect(screen.getByRole("button", { name: trigger })).toBeInTheDocument()
  })

  it("shows the delivery note", async () => {
    setup({
      runOverrides: { status: "COMPLETED", delivery_note: "The project folder is missing." },
    })
    await loaded()
    expect(await screen.findByRole("alert")).toHaveTextContent("The project folder is missing.")
  })

  it("capitalises the first letter of a delivery note", async () => {
    setup({ runOverrides: { status: "COMPLETED", delivery_note: "the files were not sent" } })
    await loaded()
    expect(await screen.findByRole("alert")).toHaveTextContent("The files were not sent")
  })

  it("shows no notice without a delivery note", async () => {
    setup({ runOverrides: { status: "COMPLETED", delivery_note: null } })
    await loaded()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })
})
