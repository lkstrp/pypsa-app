# Budgets

With budgets on, every account has a wallet, and answers and runs are paid from its balance.
The settings are listed under [Billing](configuration.md#billing). Budgets exist in server mode
only.

## Switching budgets on

Set `PYPSA_APP_BILLING_ENABLED=true`, and set prices. A model or compute backend without a price
costs nothing, so it uses up no credit. The same holds for the exec host while its cpu-hour rate
is 0.

Usage is booked while budgets are off too. A wallet without a monthly credit can therefore start
below zero.

## Sign-up credit

`PYPSA_APP_BILLING_SIGNUP_CREDIT` is given once, when the account is made. It goes only to
accounts made while budgets are on and the amount is set. Other accounts do not get it later, and
a changed amount does not touch existing accounts. An admin can grant credit by hand.

An account that only holds credit can be deleted, one that has used something cannot. See
[Deleting a user](authorization.md#deleting-a-user).

## Default credit

`PYPSA_APP_BILLING_DEFAULT_MONTHLY_CREDIT` sets the monthly credit of a new wallet. A wallet is
created when it is first needed, for example at an account's first answer or run. It keeps its
credit when you change the default later.

Unset or 0 means no monthly credit. New accounts without a sign-up credit are then refused until
an admin gives them credit. It never means no limit.

The two amounts together, for a new account:

| Sign-up credit | Monthly credit | A new account |
|----------------|----------------|---------------|
| empty | empty | has nothing and is refused at its first question |
| 10 | empty | starts at 10 and gets nothing more |
| empty | 5 | starts at 5, filled up to 5 each month |
| 10 | 5 | starts at 10, filled up to 5 from the next month on |
| 3 | 5 | starts at 5, filled up to 5 each month |

## Top-ups and grants

The worker tops each wallet up to its monthly credit once per calendar month (UTC). A new wallet
gets its first top-up when it is created. A top-up never lowers a balance. An empty monthly
credit gets no top-up, but credit already in the wallet stays.

A changed credit applies at once only if the wallet has not had its turn this month. Otherwise it
applies next month.

An admin can also grant a one-off amount, which adds to the balance at once. To change a credit
or grant an amount, open **Wallet** for the user in the admin area.

## No limit

Only an admin can switch **No limit** on, in the same dialog. It is off for every new wallet.
Answers and runs are then never refused or stopped for lack of credit.

A wallet with no limit gets no top-ups. Credit in it is not removed, but usage is still booked, so
the balance falls and can go below zero.

When the limit comes back, the balance counts again as it stands. If the wallet has not had its
top-up this month, the worker fills it on its next pass. Otherwise it waits for next month. Until
then, a balance of zero or less is refused as described below. Grant an amount to open it
sooner.

## At zero

At a balance of zero or less, the app refuses new work:

- A new run is refused with HTTP 402.
- A new answer is not started. The chat shows the balance and says to ask an admin for credit.

An answer that is already being written stops before its next model call. The text written so far
stays, and the chat shows the same message.

Below zero, the worker also cancels the user's unfinished runs, queued ones included. It checks
this when it records the usage of one of those runs.

Admins are treated the same as everyone else.

## Many accounts, one person

Each new account gets the credit, so a person with several email addresses gets it several
times. With `PYPSA_APP_AUTH_REGISTRATION_VERIFY_EMAIL` on, each account needs a working
mailbox. With `PYPSA_APP_AUTH_REGISTRATION_APPROVAL` on, an admin approves each one. With both
off, anybody can make many accounts with credit.

The app does not limit the total cost of all accounts. Set that limit in the gateway in front
of the models.
