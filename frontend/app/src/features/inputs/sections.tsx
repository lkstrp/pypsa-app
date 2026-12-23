import { InputsBoard } from "./InputsBoard"
import type { InputsDescriptor } from "./kind"

export function BoardSection({ entity }: { entity: InputsDescriptor }) {
  return <InputsBoard projectId={entity.projectId} folder={entity.run} />
}
