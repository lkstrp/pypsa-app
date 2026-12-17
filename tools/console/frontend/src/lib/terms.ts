/** The glossary behind `<Term>`: what each word on the pages means. */
export const TERMS = {
  tier: "A group of eval cases of similar difficulty, scored and tracked together across batches.",
  "pass^k": "The share of cases that pass in all k trials, not just once. It rewards consistency over luck.",
  "A/A": "Two batches run on the same code. Any difference between them is noise, which shows how much to trust a change.",
  "sim-error": "The simulated user failed, not the agent. The trial is not counted in the pass rate.",
  infra: "The run broke on infrastructure, such as a timeout or a crashed service. The trial is not counted in the pass rate.",
  budget:
    "The trial hit a cap (the batch's token or EUR cap, or its own token cap) or ran out of turns before finishing. The trial is not counted in the pass rate.",
  caps: "The most a batch may spend, in tokens, in EUR or both. The batch stops once its spend reaches either cap.",
  "stops at": "The stage a trial runs to: bundle stops once the run is dispatched, results waits for the run's results.",
  reuse: "Reuse the results of cases whose code and inputs have not changed since an earlier batch, instead of running them again.",
  k: "The number of trials run for each case.",
  threshold: "The share of regression cases, from 0 to 1, that must pass all k trials for the regression gate to pass.",
  interval: "The range the true pass rate probably falls in, given how many trials ran. A wider range means less certainty.",
} as const

export type TermKey = keyof typeof TERMS
