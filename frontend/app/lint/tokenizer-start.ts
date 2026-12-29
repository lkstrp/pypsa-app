// marked runs every `start` hook on the rest of the report, and tiptap fills in a missing one with
// a hook that runs the whole tokenizer.

import type { RuleTester } from "oxlint/plugins-dev"

type RuleModule = Parameters<InstanceType<typeof RuleTester>["run"]>[1]

interface Node {
  type: string
  name?: string
  value?: unknown
  computed?: boolean
  key?: Node
  callee?: Node
  properties?: Node[]
}

interface Variable {
  defs: {
    type: string
    node: { id: Node; init?: Node | null }
    parent?: { kind?: string } | null
  }[]
}

interface Scope {
  set: Map<string, Variable>
  upper: Scope | null
}

const FACTORIES = new Set(["blockStart", "inlineStart"])
const NEVER = "neverStarts"

function keyName({ type, computed, key }: Node): unknown {
  if (type !== "Property" || computed) return undefined
  return key?.type === "Identifier" ? key.name : key?.value
}

export const tokenizerStart: RuleModule = {
  meta: {
    type: "problem",
    schema: [],
    messages: {
      missing:
        "a tokenizer needs its own `start` (tokenizer-start): use blockStart, inlineStart or neverStarts from tokenizer-start",
      wrong:
        "`start` must be blockStart(...), inlineStart(...), neverStarts or a constant holding one (tokenizer-start)",
      overridden:
        "a spread after `start` can replace it (tokenizer-start): move `start` below the spread",
    },
  },
  create(context) {
    const { sourceCode } = context

    function findVariable(node: Node): Variable | undefined {
      let scope = sourceCode.getScope(node as never) as unknown as Scope | null
      while (scope && !scope.set.has(node.name!)) scope = scope.upper
      return scope?.set.get(node.name!)
    }

    function isBounded(value: Node): boolean {
      if (value.type === "CallExpression") {
        return value.callee?.type === "Identifier" && FACTORIES.has(value.callee.name!)
      }
      if (value.type !== "Identifier") return false
      if (value.name === NEVER) return true
      const def = findVariable(value)?.defs[0]
      if (def?.type !== "Variable" || def.parent?.kind !== "const") return false
      const { id, init } = def.node
      return id.type === "Identifier" && !!init && isBounded(init)
    }

    return {
      ObjectExpression(node: { type: string }) {
        const properties = (node as Node).properties!
        const tokenize = properties.find((p) => keyName(p) === "tokenize")
        const at = properties.findLastIndex((p) => keyName(p) === "start")
        const start = properties[at]
        // A stock tokenizer spread in brings its `tokenize` along.
        if (!tokenize && !(start && properties.some((p) => p.type === "SpreadElement"))) return
        if (!start) {
          context.report({ node: tokenize!.key as never, messageId: "missing" })
        } else if (!isBounded(start.value as Node)) {
          context.report({ node: start.value as never, messageId: "wrong" })
        } else if (properties.slice(at + 1).some((p) => p.type === "SpreadElement")) {
          context.report({ node: start.key as never, messageId: "overridden" })
        }
      },
    }
  },
}
