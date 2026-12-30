// Expect: design/tokenizer-start
// Without a `start`, tiptap runs the tokenizer on the whole rest of the report.
export const tokenizerWithoutStart = {
  tokenize: (src: string) => src,
}
