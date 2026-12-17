import { useQuery } from "@tanstack/react-query"
import { BALANCE_TONE_CLASS, balanceTone } from "@/features/usage"
import { meWalletQuery } from "@/lib/api/queries"
import { useAuth, useMoney } from "@/lib/stores/auth"

/** The wallet balance as a label and a tone class, null unless billing gates runs. */
export function useBalanceCue(): { label: string; tone: string } | null {
  const billing = useAuth().version?.billing === true
  const money = useMoney()
  const { data } = useQuery({ ...meWalletQuery(), enabled: billing, retry: false })
  if (!billing || !data || !data.gating || data.balance == null) return null
  return {
    label: data.balance <= 0 ? "Out of credit" : `Balance · ${money(data.balance)}`,
    tone: BALANCE_TONE_CLASS[balanceTone(data.balance, data.monthly_credit ?? null)],
  }
}
