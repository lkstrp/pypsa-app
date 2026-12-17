import { isMapPayload, type MapPayload } from "@/features/charts/input"
import type { PayloadOf } from "@/features/charts/compilers/types"
import { fixture } from "@/test/fixtures/charts/test-fixtures"

/** A named chart fixture, which must be a map payload. */
export function payloadOf(name: string): MapPayload {
  const payload = fixture(name)
  if (!isMapPayload(payload)) throw new Error(`${name} is not a map payload`)
  return payload
}

/** A named map fixture narrowed to `kind`, throwing for another kind. */
export function payloadOfKind<K extends MapPayload["data"]["kind"]>(
  name: string,
  kind: K,
): PayloadOf<K> {
  const payload = payloadOf(name)
  const isKind = (p: PayloadOf<MapPayload["data"]["kind"]>): p is PayloadOf<K> =>
    p.data.kind === kind
  if (!isKind(payload)) {
    throw new Error(`${name} is a ${payload.data.kind} payload, not ${kind}`)
  }
  return payload
}
