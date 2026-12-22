export function isNumericDtype(dtype: string | undefined): boolean {
  return (
    !!dtype && (dtype.startsWith("int") || dtype.startsWith("uint") || dtype.startsWith("float"))
  )
}
