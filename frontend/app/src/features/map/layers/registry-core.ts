import { z } from "zod"
import type { LayerInstance, LayerRegistry, LayerType } from "./contract"

// `F = never` (no frames) is its own member: `QueryOptions<never>` is not assignable to `QueryOptions<any>`.
// oxlint-disable-next-line typescript/no-explicit-any
type AnyLayerType = LayerType<any, any, any> | LayerType<any, any, never>

export function createRegistry(types: AnyLayerType[]): LayerRegistry {
  const byId = new Map<string, LayerType<unknown, unknown, unknown>>()
  for (const type of types) {
    if (byId.has(type.id)) throw new Error(`Duplicate layer type "${type.id}"`)
    byId.set(type.id, type as LayerType<unknown, unknown, unknown>)
  }

  const branches = types.map((type) =>
    z.strictObject({
      id: z.string(),
      type: z.literal(type.id),
      source: type.source,
      params: type.params,
      visible: z.boolean(),
      opacity: z.number().min(0).max(1).optional(),
      name: z.string().optional(),
    }),
  )
  if (branches.length === 0) throw new Error("A layer registry needs at least one type")
  const instanceSchema = z.discriminatedUnion(
    "type",
    branches as [(typeof branches)[number], ...(typeof branches)[number][]],
  ) as unknown as z.ZodType<LayerInstance>

  const get = (type: string) => {
    const found = byId.get(type)
    if (!found) throw new Error(`Unknown layer type "${type}"`)
    return found
  }

  return {
    get,
    typesFor: (source) => types.filter((t) => t.accepts(source)).map((t) => t.id),
    inferType: (source) => types.find((t) => t.accepts(source))?.id ?? null,
    defaults: (type) => get(type).params.parse({}),
    parse: (raw) => instanceSchema.parse(raw),
    instanceSchema,
    jsonSchema: () => z.toJSONSchema(instanceSchema, { io: "input" }),
  }
}
