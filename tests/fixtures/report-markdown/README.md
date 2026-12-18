# Report markdown dialect

The syntax a report may use. Every file in `examples/` is checked on both
sides: the editor test `frontend/app/src/features/reports/doc/dialect.test.ts`
and the backend test `tests/backend/services/charts/test_directive_fixtures.py`.

## Save model

The editor saves the whole document in standard form. A second save changes
nothing, and an edit in one block changes no other block. `examples/<name>.md`
is a source; `examples/<name>.standard.md`, when present, is the form the
editor saves it as (escapes, table padding). Without one, the source is
already standard. `expected.json` lists, per example, the entity refs
(`[kind, id]` in order) and the number of `::chart` directives.

## Supported syntax

| Syntax | Standard form |
| --- | --- |
| Headings | `## Title` |
| Paragraphs | text separated by a blank line |
| Emphasis | `**bold**`, `*italic*`; literal `_` and `*` in text are escaped (`snake\_case`) |
| Code spans and fences | `` `code` ``, and a fence with an optional language |
| Lists | `- item`, `1. item` |
| Tables | GFM tables, cells padded to a minimum width |
| Links and images | `[text](url)`, `![alt](path)` |
| Blockquotes | `> quote` |
| Alert callouts | `> [!NOTE]`, also `TIP`, `IMPORTANT`, `WARNING`, `CAUTION` |
| Rules | `---` |
| Charts | `::chart{...}` on its own line |
| Rows | `:::row` ... `:::`, holding charts or prose |
| Entity refs | `:run{id="..."}`, `:network{id="..."}`, `:report{id="..."}` |
| Highlight | `==text==`; a typed `==` that would open a highlight or a chip is saved as `\==` |
| Math | `$x_i$`, `$$x_i$$` inline, and a `$$` block on its own lines |

Math is kept exactly as written and shown as its raw source. It is not
rendered yet. The dollar rule: the opening `$` is not followed by whitespace,
the closing `$` is not preceded by whitespace and not followed by a digit, `\$`
never opens math, and a span stays on one line. So `$5 and $10` is plain
text, `$2^n$` is math, and `$x_i$` inside a code span is left alone. `\$` is
plain text, kept only where the `$` would otherwise open math, and so is a
`$` typed in the editor.

Definition lists have no support of their own; both forms stay plain
paragraphs (`definition-list.md`).

## Verbatim fallbacks

Anything else is kept as written and never rendered:

- `OpaqueBlock` for blocks: an unknown `:::` container, an unknown `::` leaf,
  an HTML block, an HTML comment, and a `$$` display-math block.
- `OpaqueInline` for inline: math, inline HTML (`<kbd>Ctrl</kbd>`,
  `<sup>`, `<span style>`, `<br>`, an unmatched open or close tag) and
  `==...==` whose content contains `==`. A highlight whose content holds
  another inline chip, such as `==$x_i$==`, is kept as one verbatim chip too.

The editor reads an entity ref inside a chip as chip text, not as a ref, so
the examples never put one there.

## Agent prompt

`src/pypsa_app/backend/agent/context/families/reports.md` is the prompt the
report agent reads. It must mirror the list above.
