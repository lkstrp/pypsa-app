import { QueryClient } from "@tanstack/react-query"
import { reportDoc } from "@/test/fixtures/documents"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { NetworkEntry, RunListResponse, RunResponse } from "@/lib/api/types"
import { useDialogStore } from "@/lib/stores/dialogs"
import { EMPTY_CONTENTS, stubFetch } from "@/test/query-harness"
import { pushFields, resolveLocation, resolveTab, tabHref, tabKey } from "./codec"
import { parseStoredProject } from "./layout/persistence"
import { refKey } from "./layout/model"
import { refOf } from "./layout/store"
import { renderers } from "./registry"
import { allFields, KINDS, kindOf, type FieldName, type TabDescriptor } from "./kinds"
import { nonDefault } from "@/test/fixtures/field-probe"
import type { ExplorerCtx, ExplorerKind, SectionDef, TabKind, TabState } from "./types"

const run = (status: RunResponse["status"]): RunResponse => ({
  id: "r1",
  project_id: "p1",
  effective_role: "editor",
  backend: { id: "b1", name: "local", is_active: true },
  configfile: "config/test.yaml",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  status,
  study_id: null,
  created_at: "2026-01-01T00:00:00Z",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
  keep: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  cancelled_for_budget: false,
  core_seconds: null,
  work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
})

interface Sample {
  desc: TabDescriptor
  /** The id as it appears after the segment, for an encodeId check. */
  id: string
  entities: unknown[]
  /** Whether decodeId rejects a slash. */
  idKind: boolean
  /** One tab per project: it has no id to reject. */
  singleton?: true
  /** The descriptor under another project, for a kind whose descriptor nests others. */
  inProject?: (projectId: string) => TabDescriptor
}

const SAMPLES: Record<keyof typeof KINDS, Sample> = {
  inputs: {
    desc: { kind: "inputs", run: "eu-sector-myopic", projectId: "p1" },
    id: "eu-sector-myopic",
    entities: [{ kind: "inputs", run: "eu-sector-myopic", projectId: "p1" }],
    idKind: false,
  },
  map: {
    desc: { kind: "map", projectId: "p1", mapId: "m1" },
    id: "m1",
    entities: [{ id: "m1", name: "Plan" }],
    idKind: false,
  },
  network: {
    desc: { kind: "network", path: "results/base.nc", projectId: "p1" },
    id: "results/base.nc",
    entities: [{ projectId: "p1", path: "results/base.nc" }],
    idKind: false,
  },
  report: {
    desc: { kind: "report", reportId: "rep1", projectId: "p1" },
    id: "rep1",
    entities: ["rep1"],
    idKind: true,
  },
  compare: {
    desc: {
      kind: "compare",
      projectId: "p1",
      a: { kind: "report", reportId: "rep1", projectId: "p1" },
      b: { kind: "run", runId: "r1", projectId: "p1" },
    },
    id: "report:rep1|run:r1",
    entities: [{ kind: "compare" }],
    idKind: false,
    inProject: (projectId) => ({
      kind: "compare",
      projectId,
      a: { kind: "report", reportId: "rep1", projectId },
      b: { kind: "run", runId: "r1", projectId },
    }),
  },
  activity: {
    desc: { kind: "activity", projectId: "p1" },
    id: "",
    entities: [{ kind: "activity", projectId: "p1" }],
    idKind: false,
    singleton: true,
  },
  home: {
    desc: { kind: "home", projectId: "p1" },
    id: "",
    entities: [{ kind: "home", projectId: "p1" }],
    idKind: false,
    singleton: true,
  },
  library: {
    desc: { kind: "library", projectId: "p1" },
    id: "",
    entities: [{ kind: "library", projectId: "p1" }],
    idKind: false,
    singleton: true,
  },
  run: {
    desc: { kind: "run", runId: "r1", projectId: "p1" },
    id: "r1",
    entities: [run("COMPLETED"), run("RUNNING")],
    idKind: true,
  },
}

describe("registry", () => {
  it("registers every kind", () => {
    expect(
      renderers()
        .map((r) => r.id)
        .sort(),
    ).toEqual(Object.keys(KINDS).sort())
    expect(Object.keys(KINDS).sort()).toEqual(Object.keys(SAMPLES).sort())
  })
})

const kinds = renderers().map((r) => [r.id, r] as [keyof typeof KINDS, TabKind])

describe.each(kinds)("kind %s", (id, kind) => {
  const sample = SAMPLES[id]

  it("is registered under its own id", () => {
    expect(kind.id).toBe(id)
    expect(kind.isDescriptor(sample.desc)).toBe(true)
    expect(kind.isDescriptor({ kind: "other" })).toBe(false)
    expect(kind.isDescriptor(null)).toBe(false)
  })

  it("declares content and inspector sections with unique ids", () => {
    expect(kind.content).toBeDefined()
    expect(Array.isArray(kind.inspector)).toBe(true)
    const ids = kind.inspector.map((s) => s.id)
    expect(new Set(ids).size).toBe(ids.length)
  })

  it("has unique field and section names", () => {
    const names = allFields(kind).map((f) => f.name)
    expect(new Set(names).size).toBe(names.length)
    const ids = kind.sections.map((s) => s.id)
    expect(new Set(ids).size).toBe(ids.length)
  })

  it("accepts every declared section id in its section field", () => {
    const field = allFields(kind).find((f) => f.name === "section")
    if (!field) return
    for (const s of kind.sections) expect(field.codec.parse(s.id)).toBe(s.id)
  })

  it("defaults to a declared section", () => {
    const ids = kind.sections.map((s) => s.id)
    for (const entity of sample.entities) expect(ids).toContain(kind.defaultSection(entity))
  })

  it("keys tabs stably", () => {
    expect(tabKey({ ...sample.desc })).toBe(tabKey(sample.desc))
  })

  it("encodes its id into the href", () => {
    expect(kind.encodeId(sample.desc)).toBe(sample.id)
    expect(tabHref(sample.desc)).toBe(`/projects/p1/${kind.segment}/${sample.id}`)
    expect(kind.decodeId(sample.id, "p1")).toEqual(sample.desc)
  })

  it("round-trips every field at a non-default value", () => {
    const fields = Object.fromEntries(
      allFields(kind).map((f) => [f.name, nonDefault(f)]),
    ) as Record<FieldName, string>
    const href = tabHref(sample.desc, fields)
    const [pathname, search] = href.split("?")
    const resolved = resolveTab(pathname, search)
    expect(resolved).toMatchObject({ desc: sample.desc, fields })
    for (const f of allFields(kind)) {
      const one = { [f.name]: nonDefault(f) } as Partial<Record<FieldName, string>>
      const [p, q] = tabHref(sample.desc, one).split("?")
      expect(resolveTab(p, q)?.fields[f.name as FieldName]).toBe(nonDefault(f))
    }
  })

  it("omits defaults and empties and reads absent fields as null", () => {
    const fields = Object.fromEntries(
      allFields(kind).flatMap((f, i) => [[f.name, i % 2 ? f.codec.format(f.default) : ""]]),
    ) as Record<FieldName, string>
    const href = tabHref(sample.desc, fields)
    expect(href).toBe(`/projects/p1/${kind.segment}/${sample.id}`)
    const resolved = resolveTab(href)
    for (const f of allFields(kind)) expect(resolved?.fields[f.name as FieldName]).toBeNull()
  })

  it("decodes a url under project A to a descriptor owned by A", () => {
    expect(kind.decodeId(sample.id, "A")).toEqual(
      sample.inProject?.("A") ?? { ...sample.desc, projectId: "A" },
    )
    expect(resolveTab(`/projects/A/${kind.segment}/${sample.id}`)?.desc.projectId).toBe("A")
  })

  it("emits the descriptor's own project in its href", () => {
    expect(tabHref({ ...sample.desc, projectId: "B" })).toBe(
      `/projects/B/${kind.segment}/${sample.id}`,
    )
  })

  it("rejects a descriptor without a string projectId", () => {
    const { projectId: _gone, ...bare } = sample.desc
    expect(kind.isDescriptor(bare)).toBe(false)
    expect(kind.isDescriptor({ ...sample.desc, projectId: 3 })).toBe(false)
  })

  it.skipIf(sample.singleton)("rejects an empty id", () => {
    expect(kind.decodeId("", "p1")).toBeNull()
  })

  it.skipIf(!sample.singleton)("rejects any id", () => {
    expect(kind.decodeId("x", "p1")).toBeNull()
  })

  describe("persistence", () => {
    const fields = Object.fromEntries(
      allFields(kind).map((f) => [f.name, nonDefault(f)]),
    ) as TabState["fields"]
    const scratchSection = kind.sections.find((s) => s.scratch)
    const scratch = scratchSection?.scratch
      ? { [scratchSection.id]: scratchSection.scratch.initial }
      : {}
    const key = refKey(refOf(sample.desc))
    const parsedViewState = (viewState: Record<string, unknown>) =>
      parseStoredProject({ layout: { root: null }, viewState }, "p1").viewState
    const parsed = (state: unknown) => parsedViewState({ [key]: state })[key]

    it("accepts the view state of a round-tripped surface unchanged", () => {
      expect(parsed({ fields, scratch })).toEqual({ fields, scratch })
    })

    it("drops an unknown kind", () => {
      expect(parsedViewState({ "nope:x": { fields, scratch } })).toEqual({})
    })

    it("drops an undeclared field", () => {
      expect(parsed({ fields: { ...fields, bogus: "x" }, scratch })?.fields).toEqual(fields)
    })

    it.skipIf(!scratchSection)(
      "drops a scratch slot that is not a record and keeps a parsed one",
      () => {
        const slot = scratchSection!.id
        expect(parsed({ fields, scratch: { [slot]: "x" } })?.scratch).toEqual({})
        expect(parsed({ fields, scratch })?.scratch).toEqual(scratch)
      },
    )

    it("drops an undeclared scratch slot", () => {
      expect(parsed({ fields, scratch: { ...scratch, bogus: {} } })?.scratch).toEqual(scratch)
    })

    it.each(kind.sections.filter((s) => !s.scratch).map((s) => s.id))(
      "drops a slot for %s, which has no scratch",
      (slot) => {
        expect(parsed({ fields, scratch: { [slot]: {} } })?.scratch).toEqual({})
      },
    )

    it.skipIf(allFields(kind).length === 0)(
      "removes a default-valued field and keeps the state",
      () => {
        const first = allFields(kind)[0]
        const state = parsed({ fields: { ...fields, [first.name]: first.default }, scratch })
        expect(state).toBeDefined()
        expect(state?.fields).not.toHaveProperty(first.name)
      },
    )
  })

  if (sample.idKind) {
    it("rejects an id with a slash", () => {
      expect(kind.decodeId("a/b", "p1")).toBeNull()
      expect(kind.decodeId("a/b/", "p1")).toBeNull()
      expect(kind.decodeId("/", "p1")).toBeNull()
    })

    it("accepts one trailing slash", () => {
      expect(resolveTab(`/projects/p1/${kind.segment}/${sample.id}/`)?.desc).toEqual(sample.desc)
    })
  }
})

describe.each(
  renderers().flatMap((k) =>
    (k.sections as readonly SectionDef[])
      .filter((s) => s.scratch)
      .map((s) => [`${k.id}.${s.id}`, s] as const),
  ),
)("%s scratch section", (_label, section) => {
  it("parses its own initial unchanged", () => {
    expect(section.scratch!.parse(section.scratch!.initial)).toEqual(section.scratch!.initial)
  })

  it("fills a partial record from initial", () => {
    expect(section.scratch!.parse({})).toEqual(section.scratch!.initial)
  })

  it("rejects a non-record", () => {
    expect(section.scratch!.parse("x")).toBeNull()
    expect(section.scratch!.parse(null)).toBeNull()
  })
})

describe("scratch persistence", () => {
  const desc: TabDescriptor = { kind: "network", path: "n.nc", projectId: "p1" }
  const load = (scratch: unknown, d: TabDescriptor = desc) => {
    const key = refKey(refOf(d))
    return parseStoredProject(
      { layout: { root: null }, viewState: { [key]: { fields: {}, scratch } } },
      "p1",
    ).viewState[key].scratch
  }

  it("drops a map slot with non-list keys and keeps a sibling tables slot", () => {
    expect(load({ map: { keys: "a" }, tables: { buses: { sortBy: "x" } } })).toEqual({
      tables: { buses: { sortBy: "x" } },
    })
  })

  it("fills a map slot missing active and drops a key the map no longer keeps", () => {
    expect(load({ map: { keys: ["a"], basemap: "dark" } })).toEqual({
      map: { keys: ["a"], active: "" },
    })
  })

  it("drops a tables slot with a wrongly typed key", () => {
    expect(load({ tables: { buses: { offset: "3" } } })).toEqual({})
  })

  it("drops a jobs slot with a non-boolean dimCached", () => {
    const runDesc: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    expect(load({ jobs: { dimCached: "yes" } }, runDesc)).toEqual({})
  })
})

describe("registry", () => {
  it("keys tabs as kind:identity", () => {
    expect(tabKey({ kind: "network", path: "results/base.nc", projectId: "p1" })).toBe(
      "network:results/base.nc",
    )
    expect(tabKey({ kind: "report", reportId: "rep1", projectId: "p1" })).toBe("report:rep1")
    expect(tabKey({ kind: "run", runId: "r1", projectId: "p1" })).toBe("run:r1")
  })

  it("picks the run section from its status", () => {
    expect(KINDS.run.defaultSection(run("COMPLETED"))).toBe("overview")
    expect(KINDS.run.defaultSection(run("RUNNING"))).toBe("execution")
  })

  it("leaves the run section open without a loaded run", () => {
    expect(KINDS.run.defaultSection(undefined)).toBeUndefined()
  })

  it("pushes history on the map fields only", () => {
    expect(pushFields(kindOf(SAMPLES.network.desc))).toEqual([
      "carrier",
      "size",
      "buscolor",
      "width",
      "branchcolor",
      "buscmap",
      "branchcmap",
      "flow",
      "pie",
      "split",
      "scale",
      "hidden",
      "hiddencarriers",
      "geometry",
    ])
    expect(pushFields(kindOf(SAMPLES.run.desc))).toEqual([])
    expect(pushFields(kindOf(SAMPLES.report.desc))).toEqual([])
  })

  it("serializes a network href with several fields in a fixed order", () => {
    const href = tabHref(
      { kind: "network", path: "results/base.nc", projectId: "p1" },
      {
        t: "2024-01-01T00:00:00Z",
        scale: "2",
        split: "1",
        pie: "0",
        buscolor: "carrier",
        size: "p_nom",
        carrier: "H2",
        section: "tables",
        row: "coal 1",
        component: "Generator",
      },
    )
    expect(href).toBe(
      "/projects/p1/networks/results/base.nc?component=Generator&row=coal+1&section=tables&carrier=H2&size=p_nom&buscolor=carrier&pie=0&split=1&scale=2&t=2024-01-01T00%3A00%3A00Z",
    )
  })

  it("has unique segments", () => {
    const segments = kinds.map(([, k]) => k.segment)
    expect(new Set(segments).size).toBe(segments.length)
  })

  it("round-trips a network path with slashes and a percent sign", () => {
    const desc: TabDescriptor = {
      kind: "network",
      path: "a b/100%/c#d.nc",
      projectId: "p1",
    }
    const href = tabHref(desc)
    expect(href).toBe("/projects/p1/networks/a%20b/100%25/c%23d.nc")
    expect(resolveTab(href)?.desc).toEqual(desc)
  })

  it("leaves a malformed escape as typed", () => {
    expect(resolveTab("/projects/p1/networks/bad%E0%A4%A.nc")?.desc).toEqual({
      kind: "network",
      path: "bad%E0%A4%A.nc",
      projectId: "p1",
    })
  })

  it("does not resolve unknown segments or an empty id", () => {
    expect(resolveTab("/projects/p1/overview")).toBeNull()
    expect(resolveTab("/projects/p1/runs")).toBeNull()
    expect(resolveTab("/projects/p1/runs/a/b")).toBeNull()
    expect(resolveTab("/projects/p1/reports/a/b")).toBeNull()
  })

  it("drops the old view alias", () => {
    expect(resolveTab("/projects/p1/networks/n.nc", "view=tables")?.fields.section).toBeNull()
  })

  it("classifies locations", () => {
    expect(resolveLocation("/projects/p", "", "p")).toEqual({ status: "root" })
    expect(resolveLocation("/projects/p/", "", "p")).toEqual({
      status: "root",
    })
    expect(resolveLocation("/projects/p/runs/r1", "section=execution", "p")).toMatchObject({
      status: "tab",
      tab: { desc: { kind: "run", runId: "r1", projectId: "p" } },
    })
    expect(resolveLocation("/projects/p/overview", "", "p")).toEqual({
      status: "unknown",
    })
  })
})

describe("explorer contract", () => {
  const ctx = (canEdit: boolean, open = vi.fn()): ExplorerCtx => ({
    projectId: "p1",
    canEdit,
    open,
    startRename: vi.fn(),
    queryClient: new QueryClient(),
  })
  const net = (over: Partial<NetworkEntry>) =>
    ({
      path: "results/networks/base.nc",
      name: "base",
      state: "ready",
      origin: "workflow",
      ...over,
    }) as NetworkEntry
  const listedRun = (status: string) =>
    ({ ...run("RUNNING"), status }) as RunListResponse["data"][number]
  const report = {
    id: "rep1",
    name: "Plan",
    network_paths: ["a.nc", "b.nc"],
  } as never
  const shown = () => useDialogStore.getState().open

  beforeEach(() => useDialogStore.setState({ open: null }))

  it("sorts the explorer kinds Reports, Networks, Inputs, Runs, Maps by order", () => {
    const explorers = renderers()
      .map((k) => ("explorer" in k ? (k.explorer as ExplorerKind<unknown>) : null))
      .filter((e): e is ExplorerKind<unknown> => !!e)
      .sort((a, b) => a.order - b.order)
    expect(explorers.map((e) => e.label)).toEqual(["Reports", "Networks", "Inputs", "Runs", "Maps"])
  })

  describe("reports", () => {
    const { explorer } = KINDS.report
    it("describes a row with its network count", () => {
      const row = explorer.rowOf(report, "p1")
      expect(row).toMatchObject({
        desc: { kind: "report", reportId: "rep1", projectId: "p1" },
        label: "Plan",
      })
      expect(row.trailing).toMatchObject({
        props: { "aria-label": "2 networks" },
      })
      expect(
        explorer.rowOf({ ...(report as object), network_paths: [] } as never, "p1").trailing,
      ).toBeUndefined()
    })

    it("offers actions to editors only", () => {
      expect(explorer.actions(report, ctx(false))).toEqual([])
      expect(explorer.categoryActions(ctx(false))).toEqual([])
      const [del] = explorer.actions(report, ctx(true))
      del.onSelect()
      expect(shown()).toEqual({
        kind: "delete-report",
        projectId: "p1",
        id: "rep1",
        label: "Plan",
      })
    })

    it("opens the report it creates", async () => {
      const http = stubFetch()
      http.route(
        "/api/v1/projects/p1/documents",
        reportDoc({ id: "new1", name: "New report", project_id: "p1" }),
        201,
      )
      http.route("/api/v1/projects/p1/contents", EMPTY_CONTENTS)
      const open = vi.fn()
      const [create] = explorer.categoryActions(ctx(true, open))
      expect(create.label).toBe("Create report")
      create.onSelect()
      await vi.waitFor(() =>
        expect(open).toHaveBeenCalledWith({
          kind: "report",
          reportId: "new1",
          projectId: "p1",
        }),
      )
      expect(http.requests.find((r) => r.method === "POST")?.body).toMatchObject({
        kind: "report",
        name: "New report",
      })
    })
  })

  describe("networks", () => {
    const { explorer } = KINDS.network
    it("describes ready, converting and failed rows", () => {
      expect(explorer.rowOf(net({ run_id: "r9" }), "p1")).toMatchObject({
        desc: {
          kind: "network",
          path: "results/networks/base.nc",
          projectId: "p1",
        },
        label: "base",
        group: "run:r9",
        minor: false,
        status: undefined,
        note: undefined,
      })
      expect(explorer.rowOf(net({ path: "x.nc", state: "converting" }), "p1")).toMatchObject({
        group: "folder:",
        minor: false,
        title: "x.nc",
        status: "running",
        note: "Converting…",
      })
      expect(explorer.rowOf(net({ run_id: "r9", path: "other/base.nc" }), "p1")).toMatchObject({
        group: "run:r9",
        minor: true,
      })
      expect(explorer.rowOf(net({ state: "failed", error: "boom" }), "p1")).toMatchObject({
        status: "failed",
        note: "boom",
        title: "boom",
      })
      expect(explorer.rowOf(net({ state: "failed" }), "p1")).toMatchObject({
        note: "Conversion failed",
        title: "results/networks/base.nc",
      })
    })

    it("deletes uploads only, and only for editors", () => {
      expect(explorer.actions(net({ origin: "workflow" }), ctx(true))).toEqual([])
      expect(explorer.actions(net({ origin: "upload" }), ctx(false))).toEqual([])
      const [del] = explorer.actions(net({ origin: "upload" }), ctx(true))
      del.onSelect()
      expect(shown()).toEqual({
        kind: "delete-network",
        projectId: "p1",
        path: "results/networks/base.nc",
        label: "base",
      })
    })

    it("uploads into the project for editors only", () => {
      expect(explorer.categoryActions(ctx(false))).toEqual([])
      explorer.categoryActions(ctx(true))[0].onSelect()
      expect(shown()).toEqual({ kind: "upload-network", projectId: "p1" })
    })
  })

  describe("runs", () => {
    const { explorer } = KINDS.run
    it("describes a row and its status", () => {
      expect(explorer.rowOf(listedRun("RUNNING"), "p1")).toMatchObject({
        desc: { kind: "run", runId: "r1", projectId: "p1" },
        label: "test.yaml",
        status: "running",
      })
      expect(explorer.rowOf(listedRun("FAILED"), "p1").status).toBe("failed")
      expect(explorer.rowOf(listedRun("QUEUED"), "p1").status).toBe("queued")
      expect(explorer.rowOf(listedRun("CRASHED"), "p1").status).toBe("failed")
      expect(explorer.rowOf(listedRun("COMPLETED"), "p1").status).toBeUndefined()
      expect(explorer.empty).toBe("The assistant starts runs.")
    })

    it("offers Cancel then Delete while live, Delete once finished", () => {
      expect(explorer.actions(listedRun("RUNNING"), ctx(true)).map((a) => a.label)).toEqual([
        "Cancel run",
        "Delete",
      ])
      const [del] = explorer.actions(listedRun("COMPLETED"), ctx(true))
      expect(explorer.actions(listedRun("COMPLETED"), ctx(true))).toHaveLength(1)
      del.onSelect()
      expect(shown()).toEqual({
        kind: "delete-run",
        id: "r1",
        label: "test.yaml",
      })
      explorer.actions(listedRun("QUEUED"), ctx(true))[0].onSelect()
      expect(shown()).toEqual({
        kind: "cancel-run",
        id: "r1",
        label: "test.yaml",
      })
    })

    it("gives viewers nothing", () => {
      expect(explorer.actions(listedRun("RUNNING"), ctx(false))).toEqual([])
      expect((explorer as ExplorerKind<unknown>).categoryActions(ctx(true))).toEqual([])
    })
  })
})

describe("Project and Runs kinds", () => {
  it("keep their ids and tokens under the new labels, 300 px as a group", () => {
    const projectDesc = { kind: "library", projectId: "p1" } as const
    const runsDesc = { kind: "activity", projectId: "p1" } as const
    expect(renderers().find((k) => k.id === "library")).toMatchObject({
      token: "lib",
      groupWidth: 300,
    })
    expect(renderers().find((k) => k.id === "activity")).toMatchObject({
      token: "act",
      groupWidth: 300,
    })
    expect(kindOf(projectDesc).useName(projectDesc)).toBe("Project")
    expect(kindOf(runsDesc).useName(runsDesc)).toBe("Runs")
  })
})
