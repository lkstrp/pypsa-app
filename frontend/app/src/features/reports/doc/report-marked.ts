/**
 * The `marked` instance of one report editor, whose lexer keeps marked's own block and mask work
 * linear.
 */
import {
  Lexer,
  Marked,
  type MarkedOptions,
  type Token,
  type Tokenizer,
  type TokensList,
} from "marked"
import type { SourceScope } from "@/lib/directive"
import { lineAt } from "./tokenizer-start"

/**
 * How deep blocks may nest. marked lexes a nested quote again at every level when a line without a
 * `>` follows it, and whether the stack overflows first depends on how the engine compiled it.
 */
export const MAX_BLOCK_DEPTH = 200

interface BlockScope extends SourceScope {
  /** How many `blockTokens` calls are running, this one included. */
  depth: number
  /** The next line with text in it, as the remaining length there. */
  textAhead?: number
  /** The inline work the lexer of this source has queued. */
  queued: unknown[]
  /** The tokens of this lexer, whose `links` hold the link definitions read so far. */
  tokens: TokensList
  /** Where the last underline walk stopped, as the remaining length there. */
  underline?: { at: number; found: boolean }
}

let currentBlock: BlockScope | undefined
interface InlineScope {
  /** The kinds of inline HTML found unclosed, so that each is looked for once. */
  missed: Set<string>
  /** The end of the last word an email address could start in, as the remaining length there. */
  word?: { end: number; isAddress: boolean }
}

let currentInline: InlineScope | undefined

/** The source `blockTokens` is lexing, so that lookups into it can be shared. */
export function blockScope(): BlockScope | undefined {
  return currentBlock
}

/**
 * Whether marked reads the first two lines of `src` as a table, asked of those alone because its
 * table rule first takes in the rest of the source.
 */
export function opensTable(src: string, prepare = (lines: string) => lines): boolean {
  const header = lineAt(src, 0)
  const lines = `${header}\n${lineAt(src, header.length + 1)}`
  // A lexer of its own, so that the cells it queues are dropped with it.
  const { tokenizer } = new Lexer() as unknown as { tokenizer: Tokenizer }
  return tokenizer.table(prepare(lines)) !== undefined
}

/** State shared by the tokenizers of one `inlineTokens` call. */
export function inlineScope(): InlineScope {
  return currentInline ?? { missed: new Set() }
}

const LONG_WHITESPACE = /(?<!\s)\s{1001,}/g

/** Replaces the long inner whitespace runs, on which a trailing-whitespace pattern is quadratic. */
export function replaceLongWhitespace(text: string, replace: (run: string) => string): string {
  return text.replace(LONG_WHITESPACE, (run: string, offset: number) =>
    offset + run.length === text.length ? run : replace(run),
  )
}

export function capWhitespace(text: string): string {
  return replaceLongWhitespace(text, (run) => run.slice(0, 1000))
}

const TABLE = Lexer.rules.block.gfm.table.source
/** What marked's table rule matches after the delimiter row, up to the end of the table. */
const TABLE_BODY = TABLE.slice(TABLE.indexOf("(?:\\n(("))

/**
 * Ends a paragraph at a table's delimiter row, where marked's rule looks ahead over the whole
 * table.
 */
function boundTableAhead(paragraph: RegExp): RegExp {
  return new RegExp(
    paragraph.source.replace(TABLE_BODY, () => "(?:\\n|$)"),
    paragraph.flags,
  )
}

class ReportLexer extends Lexer {
  /** The token lists `blockTokens` filled, at every depth. */
  private blockLists = new Set<Token[]>()

  constructor(options?: MarkedOptions) {
    super(options)
    // marked rebuilds the mask per match, so both masking patterns never match while `replace`,
    // which unescapes, keeps working.
    const anyPunctuation = Object.assign(/(?!)/g, {
      [Symbol.replace]: (text: string, value: string) =>
        text.replace(rules.inline.anyPunctuation, value),
    })
    const { tokenizer } = this as unknown as { tokenizer: NonNullable<MarkedOptions["tokenizer"]> }
    const { rules } = tokenizer
    const block = rules.block as typeof Lexer.rules.block.gfm
    tokenizer.rules = {
      ...rules,
      block: { ...block, paragraph: boundTableAhead(block.paragraph) },
      inline: { ...rules.inline, anyPunctuation, blockSkip: /(?!)/g },
    }
  }

  lex(src: string) {
    const tokens = super.lex(src)
    // Capped only after lexing, which does arithmetic on the raw lengths.
    for (const list of this.blockLists) {
      for (const token of list) token.raw = capWhitespace(token.raw)
    }
    this.blockLists.clear()
    return tokens
  }

  blockTokens(src: string, tokens?: Token[], lastParagraphClipped?: boolean): Token[]
  blockTokens(src: string, tokens?: TokensList, lastParagraphClipped?: boolean): TokensList
  blockTokens(src: string, tokens?: TokensList, lastParagraphClipped?: boolean): TokensList {
    const outer = currentBlock
    const depth = (outer?.depth ?? 0) + 1
    if (depth > MAX_BLOCK_DEPTH) throw new RangeError("Report blocks are nested too deep")
    const { inlineQueue } = this as unknown as { inlineQueue: unknown[] }
    currentBlock = { depth, source: src, queued: inlineQueue, tokens: this.tokens }
    try {
      // The result is the list passed in, a `TokensList` only if that one was.
      const out = super.blockTokens(src, tokens, lastParagraphClipped) as TokensList
      this.blockLists.add(out)
      return out
    } finally {
      currentBlock = outer
    }
  }

  inlineTokens(src: string, tokens?: Token[]): Token[] {
    const outer = currentInline
    currentInline = { missed: new Set() }
    try {
      return super.inlineTokens(src, tokens)
    } finally {
      currentInline = outer
    }
  }
}

/** marked's escape masking, joined once instead of per match. */
function maskEscapes(masked: string): string {
  const rule = Lexer.rules.inline.gfm.anyPunctuation
  let out = ""
  let from = 0
  rule.lastIndex = 0
  for (let match; (match = rule.exec(masked));) {
    out += `${masked.slice(from, match.index)}++`
    from = rule.lastIndex
    // marked resumes this far on in its shortened mask, after a two-unit punctuation mark.
    rule.lastIndex += match[0].length - 2
  }
  return out + masked.slice(from)
}

/**
 * marked's `anyPunctuation` and `blockSkip` masking, which hides the `*` and `_` of escapes, links,
 * code spans and tags.
 */
function maskSkipped(masked: string): string {
  return maskEscapes(masked).replace(
    Lexer.rules.inline.gfm.blockSkip,
    (match: string, ...groups) => {
      // Without lookbehind support the pattern consumes the character before a code span.
      const before = (groups[1] as string | undefined)?.length ?? 0
      return `${match.slice(0, before)}[${"a".repeat(match.length - before - 2)}]`
    },
  )
}

/**
 * Whether an underline follows the first line of `src`, cached up to the line marked's heading
 * rule cannot cross.
 */
function underlineAhead(rule: RegExp, src: string, scope: BlockScope): boolean {
  if (scope.underline && src.length > scope.underline.at) return scope.underline.found
  let start = src.indexOf("\n") + 1
  while (start > 0) {
    const end = src.indexOf("\n", start)
    const probe = `x\n${src.slice(start, end === -1 ? src.length : end)}\n=\n`
    // A full match crosses the line, a shorter one ends at an underline and none at another block.
    const length = rule.exec(probe)?.[0].length
    if (length !== probe.length) {
      scope.underline = { at: src.length - start, found: length !== undefined }
      return scope.underline.found
    }
    start = end + 1
  }
  scope.underline = { at: -1, found: false }
  return false
}

const WEB_ADDRESS = /^(?:https?:\/\/|ftp:\/\/|www\.)/i
/** What marked's `url` rule takes before the `@` of an email address. */
const ADDRESS_WORD = /^[A-Za-z0-9._+-]*/

/** Whether marked's `url` rule can match at `src`, reading each word once however often it is cut. */
function opensAddress(rule: RegExp, src: string, scope: InlineScope): boolean {
  if (WEB_ADDRESS.test(src)) return true
  if (!scope.word || src.length <= scope.word.end) {
    const { length } = ADDRESS_WORD.exec(src)![0]
    // The part after the `@` decides, so the last character stands in for the word.
    const isAddress = length > 0 && src[length] === "@" && rule.test(src.slice(length - 1))
    scope.word = { end: src.length - length, isAddress }
  }
  return scope.word.isAddress
}

export function reportMarked(): Marked {
  const marked = new Marked()
  marked.use({
    tokenizer: {
      // The opaque inline claim has tried this rule, so marked would only scan again.
      tag: () => undefined,
      url(src) {
        return opensAddress(this.rules.inline.url, src, inlineScope()) ? false : undefined
      },
      table: (src) => (opensTable(src) ? false : undefined),
      // `false` runs marked's rule, which scans to the next blank line from every line.
      lheading(src) {
        if (!currentBlock) return false
        return underlineAhead(this.rules.block.lheading, src, currentBlock) ? false : undefined
      },
    },
    hooks: { emStrongMask: maskSkipped },
  })
  marked.Lexer = ReportLexer as typeof Lexer
  // `marked.lexer`, which `@tiptap/markdown` uses on nested content, names the base class.
  marked.lexer = (src, options) => new ReportLexer(options ?? marked.defaults).lex(src)
  return marked
}
