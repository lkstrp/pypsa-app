import { describe, expect, it } from "vitest"
import { useMapDocStore } from "@/features/map"
import { seedTabs } from "@/workspace/layout/test-support"
import { collectEnvironment } from "./environment"

describe("collectEnvironment", () => {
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
