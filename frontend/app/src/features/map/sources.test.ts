import { describe, expect, it } from "vitest"
import type { MapSources } from "@/lib/api/types"
import { pickerGroups } from "./sources"

const sources: MapSources = {
  networks: [{ name: "base", path: "networks/base.nc" }],
  run_files: [
    { name: "cf.tif", path: "runs/cf.tif", run_id: "00000000-0000-0000-0000-000000000001" },
  ],
  project_files: [
    { name: "regions.geojson", path: "geo/regions.geojson" },
    { name: "notes.txt", path: "notes.txt" },
  ],
}

describe("pickerGroups", () => {
  it("groups the sources with their inferred type and drops those without one", () => {
    expect(pickerGroups(sources)).toEqual([
      {
        label: "Networks",
        entries: [
          {
            source: { kind: "network", path: "networks/base.nc" },
            name: "base",
            type: "capacity_map",
          },
        ],
      },
      {
        label: "Run files",
        entries: [{ source: { kind: "file", path: "runs/cf.tif" }, name: "cf.tif", type: "grid" }],
      },
      {
        label: "Project files",
        entries: [
          {
            source: { kind: "file", path: "geo/regions.geojson" },
            name: "regions.geojson",
            type: "geometry",
          },
        ],
      },
    ])
  })

  it("applies the filter to the source", () => {
    const groups = pickerGroups(sources, (s) => s.kind === "network")
    expect(groups.map((g) => g.entries.length)).toEqual([1, 0, 0])
  })
})
