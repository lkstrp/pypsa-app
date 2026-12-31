import { describe, expect, it } from "vitest"
import { networkRefusal } from "./network-format"

// The literals must match `source_refusal` in `backend/workdir/record.py` word for word.
describe("networkRefusal", () => {
  it.each([
    [
      "grid.h5",
      'HDF5 networks are not read, only .nc networks are accepted. Convert it with: pypsa.Network("grid.h5").export_to_netcdf("grid.nc")',
    ],
    [
      "GRID.XLSX",
      'Excel networks are not read, only .nc networks are accepted. Rename the file to GRID.xlsx, then convert it with: pypsa.Network("GRID.xlsx").export_to_netcdf("GRID.nc")',
    ],
    [
      "v1.2.Grid.H5",
      'HDF5 networks are not read, only .nc networks are accepted. Rename the file to v1.2.Grid.h5, then convert it with: pypsa.Network("v1.2.Grid.h5").export_to_netcdf("v1.2.Grid.nc")',
    ],
    [
      'my "best" grid.xlsx',
      String.raw`Excel networks are not read, only .nc networks are accepted. Convert it with: pypsa.Network("my \"best\" grid.xlsx").export_to_netcdf("my \"best\" grid.nc")`,
    ],
  ])("refuses %s with the server's sentence", (name, sentence) => {
    expect(networkRefusal(name)).toBe(sentence)
  })

  it.each(["grid.nc", "BASE.NC", "notes.txt", "h5", ".h5", ""])("leaves %j alone", (name) => {
    expect(networkRefusal(name)).toBeUndefined()
  })
})
