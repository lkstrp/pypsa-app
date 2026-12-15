import { describe, expect, it } from "vitest"
import { useMapDocStore } from "@/features/map"
import { useTabStore } from "@/workspace"
import { collectEnvironment } from "./environment"

describe("collectEnvironment", () => {
  it("reports an open map that has no camera yet", () => {
    useTabStore.setState({
      activeProjectId: "p1",
      projects: {
        p1: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "m1",
                  desc: { kind: "map", projectId: "p1", mapId: "m1" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "m1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    } as never)
    useMapDocStore.setState({
      drafts: {
        m1: {
          name: "m",
          spec: { version: 1, layers: [] },
          token: "t",
          dirty: false,
          saving: false,
        },
      },
    } as never)
    expect(collectEnvironment([]).map).not.toBeNull()
  })
})
