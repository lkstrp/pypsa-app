import { describe, expect, it } from "vitest"
import { baseName, dirName, fileKind, KIND_LABEL } from "./file-kind"

const NETWORKS = new Set(["results/networks/base.record"])

describe("fileKind", () => {
  it.each([
    ["results/networks/base.record", "network"],
    ["results/base.nc", "grid"],
    ["data/era5.zarr", "grid"],
    ["data/cutout.tif", "grid"],
    ["data/cutout.tiff", "grid"],
    ["data/cutout.nc4", "grid"],
    ["data/cutout.netcdf", "grid"],
    ["resources/shapes/regions.geojson", "geometry"],
    ["resources/geo/regions.gpkg", "geometry"],
    ["resources/shapes/regions.shp", "geometry"],
    ["resources/shapes/regions.parquet", "geometry"],
    ["resources/regions.geojson", "geometry"],
    ["results/photo.jpg", "figure"],
    ["results/costs.csv", "table"],
    ["results/costs.parquet", "table"],
    ["results/costs.xlsx", "table"],
    ["results/plot.png", "figure"],
    ["results/plot.svg", "figure"],
    ["results/plot.pdf", "figure"],
    ["results/plot.html", "figure"],
    ["logs/solve.log", "log"],
    ["config.yaml", "text"],
    ["config/a.yml", "text"],
    ["README.md", "text"],
    ["notes.txt", "text"],
    ["meta.json", "text"],
    ["pins.toml", "text"],
    ["rules/build.smk", "other"],
    ["RESULTS/PLOT.PNG", "figure"],
  ])("%s is %s", (path, kind) => {
    expect(fileKind(path, NETWORKS)).toBe(kind)
  })
})

describe("path parts", () => {
  it("splits directory and basename", () => {
    expect(dirName("a/b/c.nc")).toBe("a/b")
    expect(dirName("c.nc")).toBe("")
    expect(baseName("a/b/c.nc")).toBe("c.nc")
  })
})

it("labels the text kind", () => {
  expect(KIND_LABEL.text).toBe("Text")
})
