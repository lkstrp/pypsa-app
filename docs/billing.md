# Budgets and credit

Usage is always metered. `PYPSA_APP_BILLING_ENABLED` switches budgets on: an account without
credit is then refused at its next question or run, unless an admin lifted the limit of its
wallet. Two optional amounts, in the currency of the server, give credit without an admin:

- `PYPSA_APP_BILLING_SIGNUP_CREDIT` is given once, when the account is made.
- `PYPSA_APP_BILLING_DEFAULT_MONTHLY_CREDIT` is a monthly allowance. It fills the balance up
  to its amount once per calendar month and never adds to a balance that is already higher.

| Sign-up credit | Monthly allowance | A new account |
|----------------|-------------------|---------------|
| empty | empty | has nothing and is refused at its first question |
| 10 | empty | starts at 10 and gets nothing more |
| empty | 5 | starts at 5, filled up to 5 each month |
| 10 | 5 | starts at 10, filled up to 5 from the next month on |
| 3 | 5 | starts at 5, filled up to 5 each month |

## What to know before switching budgets on

- The sign-up credit goes only to accounts made while budgets are on and the amount is set.
  Other accounts do not get it later, and a changed amount does not touch existing accounts.
  An admin can grant credit by hand.
- Usage from before budgets were switched on counts, so an account can start below zero.
- An account that only holds credit can be deleted, one that has used something cannot. See
  [Deleting a user](authorization.md#deleting-a-user).

## Many accounts, one person

Each new account gets the credit, so a person with several email addresses gets it several
times. With `PYPSA_APP_AUTH_REGISTRATION_VERIFY_EMAIL` on, each account needs a working
mailbox. With `PYPSA_APP_AUTH_REGISTRATION_APPROVAL` on, an admin approves each one. With both
off, anybody can make many accounts with credit.

The app does not limit the total cost of all accounts. Set that limit in the gateway in front
of the models.
