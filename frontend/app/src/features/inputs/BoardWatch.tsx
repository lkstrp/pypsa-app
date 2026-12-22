import { useEffect } from "react"
import { useBoard } from "@/lib/api/queries"
import { observe, tabKey } from "@/workspace"
import type { InputsDescriptor } from "./kind"

/** Feeds the Inputs board's entry ids to the attention store, rendering nothing. */
export default function InputsWatch({ desc }: { desc: InputsDescriptor }) {
  const { data } = useBoard(desc.projectId, "inputs", desc.run, { throwOnError: false })
  useEffect(() => {
    if (data) {
      observe(
        tabKey(desc),
        "inputs",
        data.figures.map((f) => f.entry_id),
      )
    }
  }, [data, desc])
  return null
}
