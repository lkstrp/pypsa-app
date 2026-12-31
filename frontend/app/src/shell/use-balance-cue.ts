import { useQuery } from "@tanstack/react-query"
import { BALANCE_TONE_CLASS, balanceTone } from "@/features/usage"
import { meWalletQuery } from "@/lib/api/queries"
import { useAuth, useMoney } from "@/lib/stores/auth"

/** The wallet balance as a label, a tone class and whether the tone warns, null unless a limit gates runs. */
export function useBalanceCue(): { label: string; tone: string; alert: boolean } | null {
  const billing = useAuth().version?.billing === true
  const money = useMoney()
  const { data } = useQuery({
    ...meWalletQuery(),
    enabled: billing,
    retry: false,
    throwOnError: false,
  })
  if (!billing || !data || !data.gating || data.no_limit || data.balance == null) return null
  const tone = balanceTone(data.balance, data.monthly_credit ?? null)
  return {
    label: data.balance <= 0 ? "Out of credit" : `Balance · ${money(data.balance)}`,
    tone: BALANCE_TONE_CLASS[tone],
    alert: tone !== "muted",
  }
}
