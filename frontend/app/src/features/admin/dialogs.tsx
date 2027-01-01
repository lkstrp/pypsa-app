/**
 * The admin form dialogs: creating a user, resetting a user's password and editing a user's wallet.
 */
import { useEffect, useRef, useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { DialogBody } from "@/components/DialogBody"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { PasswordField } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import type { UserRole } from "@/lib/api/types"
import { formatMoney, humanize } from "@/lib/format"
import {
  USER_ROLES,
  useAdminWallet,
  useCreateUser,
  useGrantCredit,
  useResetUserPassword,
  useUpdateWallet,
} from "@/lib/api/queries"
import type { WalletResponse } from "@/lib/api/types"
import type { DialogProps } from "@/lib/stores/dialogs"
import { fromMicros, toMicros } from "./amount"

export function CreateUserDialog({ onOpenChange }: DialogProps<"create-user">) {
  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [role, setRole] = useState<UserRole>("member")
  const create = useCreateUser()

  const valid = username.trim() && isValidPassword(password)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    create.mutate(
      {
        username: username.trim(),
        email: email.trim() || null,
        password,
        role,
      },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create user</DialogTitle>
          <DialogDescription>An active account with a password.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel htmlFor="create-user-username">Username</FieldLabel>
            <Input
              id="create-user-username"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="create-user-email">
              Email <span className="font-normal text-muted-foreground">(optional)</span>
            </FieldLabel>
            <Input
              id="create-user-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="user@example.org"
            />
          </Field>
          <PasswordField
            id="create-user-password"
            label="Password"
            autoComplete="new-password"
            value={password}
            onChange={setPassword}
          />
          <Field>
            <FieldLabel>Role</FieldLabel>
            <ToggleGroup
              aria-label="Role"
              variant="segmented"
              value={[role]}
              onValueChange={(v) => v[0] && setRole(v[0] as UserRole)}
            >
              {USER_ROLES.map((r) => (
                <ToggleGroupItem key={r} value={r}>
                  {humanize(r)}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
            {role === "admin" && (
              <FieldDescription>Admins manage users, backends and every project.</FieldDescription>
            )}
          </Field>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={!valid || create.isPending}>
              {create.isPending && <Loader2 className="size-4 animate-spin" />}
              Create user
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function ResetPasswordDialog({ request, onOpenChange }: DialogProps<"reset-password">) {
  const [password, setPassword] = useState("")
  const reset = useResetUserPassword()

  const valid = isValidPassword(password)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    reset.mutate({ userId: request.id, password }, { onSuccess: () => onOpenChange(false) })
  }

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Reset password</DialogTitle>
          <DialogDescription>Set a new password for “{request.label}”.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <PasswordField
            id="reset-password"
            label="New password"
            autoComplete="new-password"
            autoFocus
            value={password}
            onChange={setPassword}
          />
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={!valid || reset.isPending}>
              {reset.isPending && <Loader2 className="size-4 animate-spin" />}
              Reset password
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function UserWalletDialog({ request, onOpenChange }: DialogProps<"user-wallet">) {
  const { data: wallet } = useAdminWallet(request.id)
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Wallet</DialogTitle>
          <DialogDescription>Credit and spending limit of “{request.label}”.</DialogDescription>
        </DialogHeader>
        {wallet ? (
          <WalletForm userId={request.id} wallet={wallet} />
        ) : (
          <Loader2 className="size-4 animate-spin" aria-label="Loading wallet" />
        )}
      </DialogContent>
    </Dialog>
  )
}

function WalletForm({ userId, wallet }: { userId: string; wallet: WalletResponse }) {
  // A limit's draft is undefined until edited, so an untouched field follows the wallet's refetches.
  const [creditDraft, setCreditDraft] = useState<string>()
  const [noLimitDraft, setNoLimitDraft] = useState<boolean>()
  const [grantAmount, setGrantAmount] = useState("")
  const [note, setNote] = useState("")
  const update = useUpdateWallet(userId)
  const grant = useGrantCredit(userId)
  // The switch renders a span, on which React ignores `autoFocus`.
  const noLimitSwitch = useRef<HTMLElement>(null)
  useEffect(() => noLimitSwitch.current?.focus(), [])

  const credit = creditDraft ?? fromMicros(wallet.monthly_credit)
  const noLimit = noLimitDraft ?? wallet.no_limit
  // Undefined while the text is invalid.
  const monthlyCredit = creditDraft === undefined ? wallet.monthly_credit : toMicros(creditDraft)
  const granted = toMicros(grantAmount)
  const grantValid = typeof granted === "number" && granted > 0

  const dirty =
    noLimit !== wallet.no_limit ||
    (monthlyCredit !== undefined && monthlyCredit !== wallet.monthly_credit)
  // An invalid credit blocks only while its field is enabled, else it is left out of the request.
  const savable = dirty && (noLimit || monthlyCredit !== undefined)

  const save = (e: FormEvent) => {
    e.preventDefault()
    if (!savable) return
    update.mutate(
      { monthly_credit: monthlyCredit, no_limit: noLimit },
      {
        // An edit made while the save was in flight stays, as does a credit that was left out.
        onSuccess: () => {
          if (monthlyCredit !== undefined)
            setCreditDraft((draft) => (draft === creditDraft ? undefined : draft))
          setNoLimitDraft((draft) => (draft === noLimitDraft ? undefined : draft))
        },
      },
    )
  }

  const submitGrant = (e: FormEvent) => {
    e.preventDefault()
    if (!grantValid) return
    grant.mutate(
      { amount: granted, note: note.trim() || null },
      {
        onSuccess: () => {
          setGrantAmount("")
          setNote("")
        },
      },
    )
  }

  return (
    <>
      <DialogBody>
        <div className="flex flex-col gap-6">
          <dl className="grid grid-cols-fields gap-x-6 gap-y-1.5 text-sm">
            <dt className="text-muted-foreground">Balance</dt>
            <dd className="font-medium tabular-nums" data-testid="wallet-balance">
              {formatMoney(wallet.balance, wallet.currency)}
            </dd>
          </dl>
          <section className="flex flex-col gap-4">
            <h3 className="text-xs font-medium text-muted-foreground">Limit</h3>
            <form onSubmit={save} className="flex flex-col gap-4">
              <Field>
                <Field orientation="horizontal">
                  <Switch
                    id="wallet-no-limit"
                    ref={noLimitSwitch}
                    checked={noLimit}
                    onCheckedChange={setNoLimitDraft}
                    aria-label="No limit"
                  />
                  <FieldLabel htmlFor="wallet-no-limit">No limit</FieldLabel>
                </Field>
                <FieldDescription>
                  Answers and runs are never refused or stopped for lack of credit.
                </FieldDescription>
              </Field>
              <Field data-disabled={noLimit}>
                <FieldLabel htmlFor="wallet-credit">Monthly credit ({wallet.currency})</FieldLabel>
                <Input
                  id="wallet-credit"
                  inputMode="decimal"
                  className="tabular-nums"
                  disabled={noLimit}
                  value={credit}
                  onChange={(e) => setCreditDraft(e.target.value)}
                />
                <FieldDescription>
                  The balance is topped up to this each month. Empty means no credit.
                </FieldDescription>
              </Field>
              <Button
                type="submit"
                variant="outline"
                className="w-full md:w-auto md:self-end"
                disabled={!savable || update.isPending}
              >
                {update.isPending && <Loader2 className="size-4 animate-spin" />}
                Save limits
              </Button>
            </form>
          </section>
          <section className="flex flex-col gap-4">
            <h3 className="text-xs font-medium text-muted-foreground">One-off grant</h3>
            <form onSubmit={submitGrant} className="flex flex-col gap-4">
              <Field>
                <FieldLabel htmlFor="wallet-grant">Amount ({wallet.currency})</FieldLabel>
                <Input
                  id="wallet-grant"
                  inputMode="decimal"
                  className="tabular-nums"
                  value={grantAmount}
                  onChange={(e) => setGrantAmount(e.target.value)}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="wallet-grant-note">
                  Note <span className="text-muted-foreground">(optional)</span>
                </FieldLabel>
                <Input
                  id="wallet-grant-note"
                  maxLength={500}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                />
              </Field>
              <Button
                type="submit"
                variant="outline"
                className="w-full md:w-auto md:self-end"
                disabled={!grantValid || grant.isPending}
              >
                {grant.isPending && <Loader2 className="size-4 animate-spin" />}
                Grant credit
              </Button>
            </form>
          </section>
        </div>
      </DialogBody>
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>Close</DialogClose>
      </DialogFooter>
    </>
  )
}
