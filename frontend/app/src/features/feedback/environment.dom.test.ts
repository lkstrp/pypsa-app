import { describe, expect, it } from "vitest"
import { useMapDocStore } from "@/features/map"
import { seedTabs } from "@/workspace/layout/test-support"
import { collectEnvironment } from "./environment"

describe("collectEnvironment", () => {
  it("names no map and no network without a tab that shows one", () => {
    seedTabs([], {}, "p1")
    expect(collectEnvironment([])).toMatchObject({ project_id: "p1", network_id: null, map: null })
    seedTabs([{ kind: "report", projectId: "p1", reportId: "r1" }])
    expect(collectEnvironment([])).toMatchObject({ network_id: null, map: null })
  })

  it("reports an open map that has no camera yet", () => {
    seedTabs([{ kind: "map", projectId: "p1", mapId: "m1" }])
    useMapDocStore.setState({
      drafts: {
        m1: {
          name: "m",
          spec: { version: 1, layers: [] },
          token: 1,
          nameDirty: false,
          projectId: "p1",
          dirty: false,
          saving: false,
        },
      },
    })
    expect(collectEnvironment([]).map).not.toBeNull()
  })
})
