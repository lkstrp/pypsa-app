import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** The editor for one project file. */
export default function FileTab() {
  const desc = useDescriptor("file")
  return <TabPage kind={KINDS.file} entity={desc} />
}
