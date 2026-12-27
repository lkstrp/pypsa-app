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
| Paragraphs | text separated by a blank line; a plain-text block marker at a line start is saved with a backslash (`2030\. text`, `\# text`) |
| Emphasis | `**bold**`, `*italic*`; literal `_` and `*` in text are escaped (`snake\_case`) |
| Code spans and fences | `` `code` ``, and a fence with an optional language |
| Lists | `- item`, `1. item`, `- [ ] task`; later lines of a task are indented by two spaces |
| Tables | GFM tables, cells padded to a minimum width |
| Links and images | `[text](url)`, `![alt](path)` |
| Blockquotes | `> quote` |
| Alert callouts | `> [!NOTE]`, also `TIP`, `IMPORTANT`, `WARNING`, `CAUTION` |
| Rules | `---` |
| Charts | `::chart{...}` on its own line |
| Rows | `:::row` ... `:::`, holding charts or prose |
| Entity refs | `:run{id="..."}`, `:network{id="..."}`, `:report{id="..."}` |
| Highlight | `==text==`; a typed `==` that would open a highlight or a chip is saved as `\==` |
| Math | `$x_i$` and a `$$` block on its own lines, rendered with KaTeX |
| Footnotes | `Term[^1]` reference, `[^1]: text` definition (lazy and indented continuation), kept as written |

Math is rendered, and you edit it by clicking it. Display math is a `$$`
block on its own lines. The dollar rule: the opening `$` is not followed by whitespace,
the closing `$` is not preceded by whitespace and not followed by a digit, `\$`
never opens math, and a span stays on one line. So `$5 and $10` is plain
text, `$2^n$` is math, and `$x_i$` inside a code span is left alone. `\$` is
plain text, kept only where the `$` would otherwise open math, and so is a
`$` typed in the editor.

Definition lists have no support of their own; both forms stay plain
paragraphs (`definition-list.md`).

## Verbatim fallbacks

Anything else is kept by a verbatim node, which saves its source byte for
byte, whatever its kind. Each kind may have its own safe look and defaults to
a mono chip showing the source. Inline HTML always shows as its source and is
never rendered.

- `OpaqueBlock` for blocks: an unknown `:::` container, an unknown `::` leaf,
  an HTML block, an HTML comment, and a footnote definition (`[^1]: text` with its continuation lines).
- `OpaqueInline` for inline: `$$…$$` in the middle of a paragraph, which tools
  read differently, inline HTML (`<kbd>Ctrl</kbd>`,
  `<sup>`, `<span style>`, `<br>`, an unmatched open or close tag) and
  `==...==` whose content contains `==`, and a footnote reference (`[^1]`,
  shown as a superscript of its label only). A highlight whose content holds
  another inline chip, or math, such as `==$x_i$==`, is kept as one verbatim chip too.

The editor reads an entity ref inside a chip as chip text, not as a ref, so
the examples never put one there.

## Agent prompt

`src/pypsa_app/backend/agent/context/families/documents.md` is the prompt the
report agent reads. It teaches the syntax the agent may write and nothing
else. One general rule there covers every verbatim fallback: keep it exactly
as written, never write it. A new fallback needs no prompt change, and the
fallback list above is for developers only. A syntax enters the prompt in the
phase that ships its real node, and that phase updates the prompt.
