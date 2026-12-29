import { describe, it } from "vitest"
import { RuleTester } from "oxlint/plugins-dev"
import { tokenizerStart } from "./tokenizer-start.ts"

RuleTester.describe = describe
RuleTester.it = it

const tester = new RuleTester({
  languageOptions: { parserOptions: { lang: "ts" } },
})

const MISSING = "missing"
const WRONG = "wrong"
const OVERRIDDEN = "overridden"

tester.run("design/tokenizer-start", tokenizerStart, {
  valid: [
    `const t = { start: blockStart(/::a/), tokenize(src) {} }`,
    `const t = { start: inlineStart(/a/), tokenize: (src) => undefined }`,
    `const t = { start: neverStarts, tokenize(src) {} }`,
    `const t = { ...stock, start: neverStarts, tokenize(src) {} }`,
    `const aStart = inlineStart(/a/); const t = { start: aStart, tokenize(src) {} }`,
    `const start = blockStart(/a/); const t = { start, tokenize(src) {} }`,
    `const a = neverStarts; function f() { return { start: a, tokenize(src) {} } }`,
    // marked's own tokenizer member is another contract.
    `const t = { tokenizer: { table(src) {} } }`,
    `const a = inlineStart(/a/); const t = { ...stock, start: a }`,
    `const t = { start: 0 }`,
    `const { tokenize } = stock`,
  ],
  invalid: [
    {
      code: `const t = { start(src) { return 0 }, tokenize(src) {} }`,
      errors: [{ messageId: WRONG }],
    },
    {
      code: `const t = { start: (src) => src.indexOf("a"), tokenize(src) {} }`,
      errors: [{ messageId: WRONG }],
    },
    { code: `const t = { start: "::a", tokenize(src) {} }`, errors: [{ messageId: WRONG }] },
    { code: `const t = { tokenize(src) {} }`, errors: [{ messageId: MISSING }] },
    { code: `const t = { ...stock, tokenize(src) {} }`, errors: [{ messageId: MISSING }] },
    { code: `const t = { "tokenize": (src) => undefined }`, errors: [{ messageId: MISSING }] },
    {
      code: `const t = { start: neverStarts(), tokenize(src) {} }`,
      errors: [{ messageId: WRONG }],
    },
    { code: `const t = { start: blockStart, tokenize(src) {} }`, errors: [{ messageId: WRONG }] },
    {
      code: `let a = inlineStart(/a/); const t = { start: a, tokenize(src) {} }`,
      errors: [{ messageId: WRONG }],
    },
    {
      code: `const a = (src) => 0; const t = { start: a, tokenize(src) {} }`,
      errors: [{ messageId: WRONG }],
    },
    {
      code: `import { a } from "./a"; const t = { start: a, tokenize(src) {} }`,
      errors: [{ messageId: WRONG }],
    },
    {
      code: `const t = { start: neverStarts, ...stock, tokenize(src) {} }`,
      errors: [{ messageId: OVERRIDDEN }],
    },
    {
      code: `const t = { ...stock, start: (src) => src.search(/::a/m) }`,
      errors: [{ messageId: WRONG }],
    },
    {
      code: `const t = { start: neverStarts, ...stock }`,
      errors: [{ messageId: OVERRIDDEN }],
    },
  ],
})
