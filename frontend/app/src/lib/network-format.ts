import { stemOf } from "@/lib/stem"

/** Formats PyPSA writes that are not read, as a refusal names them. */
const REFUSED_FORMATS = new Map([
  [".h5", "HDF5"],
  [".xlsx", "Excel"],
])

/** The server's `source_refusal` of an HDF5 or Excel file `name`, repeated word for word, else `undefined`. */
export function networkRefusal(name: string): string | undefined {
  const stem = stemOf(name)
  if (!stem) return undefined
  const suffix = name.slice(stem.length)
  const lower = suffix.toLowerCase()
  const kind = REFUSED_FORMATS.get(lower)
  if (!kind) return undefined
  const source = stem + lower
  // PyPSA picks its reader by the suffix, and only in lower case.
  const convert =
    suffix === lower ? "Convert it with: " : `Rename the file to ${source}, then convert it with: `
  return (
    `${kind} networks are not read, only .nc networks are accepted. ` +
    `${convert}pypsa.Network(${JSON.stringify(source)}).export_to_netcdf(${JSON.stringify(`${stem}.nc`)})`
  )
}
