import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** The editor for a run folder's Inputs board. */
export default function InputsTab() {
  const desc = useDescriptor("inputs")
  return <TabPage kind={KINDS.inputs} entity={desc} />
}
