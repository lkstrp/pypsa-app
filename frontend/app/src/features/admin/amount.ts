/**
 * Wallet amounts: currency text to integer micro-units and back, without floating-point steps.
 */
const MICRO = 1_000_000

const AMOUNT = /^(\d+)(?:\.(\d{1,6}))?$/

/**
 * Currency text to micro-units. Accepts digits with an optional dot and one to six decimals,
 * ignoring surrounding whitespace. Blank is `null`; anything else, or a value past
 * `Number.MAX_SAFE_INTEGER` micro-units, is `undefined`.
 */
export function toMicros(text: string): number | null | undefined {
  const trimmed = text.trim()
  if (!trimmed) return null
  const match = AMOUNT.exec(trimmed)
  if (!match) return undefined
  const [, whole, fraction = ""] = match
  const micros = BigInt(whole) * BigInt(MICRO) + BigInt(fraction.padEnd(6, "0"))
  return micros > BigInt(Number.MAX_SAFE_INTEGER) ? undefined : Number(micros)
}

/** Micro-units to currency text, the inverse of `toMicros`. `null` is blank. */
export function fromMicros(micros: number | null): string {
  if (micros === null) return ""
  const whole = Math.trunc(micros / MICRO)
  const fraction = String(micros % MICRO)
    .padStart(6, "0")
    .replace(/0+$/, "")
  return fraction ? `${whole}.${fraction}` : String(whole)
}
