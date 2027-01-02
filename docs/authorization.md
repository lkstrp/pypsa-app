# Authorization

Who can do what, and why. Two independent layers: an instance-wide role and account
status on each user, and a project-scoped role resolved per user and project. Nothing else
computes a project role: one ladder resolves it once and every action takes that result
rather than re-deriving it.

## Instance roles and statuses

A user's `role` is one of two values, unrelated to whether the account can sign in at all:

| Role | Capabilities |
|------|--------------|
| `member` | no instance administration; project access is entirely membership-driven |
| `admin` | instance administration: users, backends, settings, cache, and every project, run and session |

A user's `status` is the account lifecycle, independent of role — a disabled admin still
carries the `admin` role, it just cannot sign in:

| Status | Meaning | Enters via |
|--------|---------|------------|
| `pending` | registered but not yet usable | self-registration, when `PYPSA_APP_AUTH_REGISTRATION_APPROVAL` is on |
| `active` | can sign in and act | setup, admin-created users, self-registration with approval off, `POST /api/v1/admin/users/{user_id}/approve`, `POST /api/v1/admin/users/{user_id}/enable` |
| `disabled` | blocked from signing in, sign-ins ended | `POST /api/v1/admin/users/{user_id}/disable` (also serves as "reject" for a pending account) |

Self-registration opens once the setup is done: until then, signing up and confirming a
sign-up are refused with 409.

Transitions: `pending -> active` (`POST /api/v1/admin/users/{user_id}/approve`, 400 unless currently pending) and
`disabled -> active` (`POST /api/v1/admin/users/{user_id}/enable`, 400 unless currently disabled) both leave role
untouched. `POST /api/v1/admin/users/{user_id}/disable` refuses the caller's own account,
and ends every sign-in of the target in the same transaction.

Demoting, disabling and deleting an account all refuse the last remaining admin with 409. Only
active admins with a password count as remaining, since no one can sign in without one.

The gate every route sits behind 401s an
anonymous caller and 403s a pending or disabled one before any project role is even
considered.

### Sign-ins

A sign-in ends after `PYPSA_APP_AUTH_SESSION_TTL` without use (7 days by default) and 30 days
after signing in in any case. Changing the password, a reset by mail, an admin's reset and
disabling the account end the user's sign-ins in the same transaction, so either both happen or
neither. A password
change ends the one that made it too and gives that browser a new one. A login that checked the
old password while a reset ran is refused.

### Usernames

A new username has 1 to 64 characters out of `A-Z a-z 0-9 . _ -`, after surrounding
whitespace is trimmed. It keeps the case it was typed in, but uniqueness ignores
case: with `Alice` registered, `alice`, `ALICE` and `alice ` are all the same name.
Setup, registration and admin user creation refuse a name already taken in any case
with 409, and a blank or invalid name with 422. Names made before this rule stay as
they are and remain valid for sign-in and lookup. Login accepts the username in
any case and with surrounding whitespace. The database enforces uniqueness with a unique
index on `lower(username)`. SQLite's `lower()` folds ASCII only, so on SQLite case
variants of an older non-ASCII name count as different names.

### Wrong passwords

After 10 wrong passwords within 10 minutes for one typed username or email, further
sign-ins with it are refused with 429, also with the right password. The answer names the
waiting time and is the same for a name nobody has. A right password neither counts nor
resets the count. A username and its email address count separately. This comes on top of
the limit per internet address.

Open sign-ins stay valid while a name is refused. The form for a new password counts wrong
tries of the current one separately, so an attack on the login does not block it.
`PYPSA_APP_INFRA_RATELIMIT_ENABLED` turns both counts off together with the other limits.

### Sign-up by mail

While `PYPSA_APP_AUTH_REGISTRATION_VERIFY_EMAIL` is on, a sign-up creates no account until
the link mailed to its address is used.

- An address can have several open sign-ups, each with its own name, password and link, valid
  for 24 hours. A later one changes no earlier one.
- Any valid link of an address together with the password of one of its open sign-ups
  completes that one, and the others of the address are deleted.
- One address gets at most three mails in an hour, links and "somebody tried to sign up with
  your address" notices together. Above the limit nothing new is stored or sent, mails still
  waiting for a retry are tried again at once, and the answer is the same.

With the setting off, addresses are not checked. The account exists at once, sign-up shows
whether an address has an account, and the search for project members does not find the new
account by its address, only by name.

### Forgotten password

With a mail server configured, the login page links to a form that mails a link to choose a new
password. Without one it says to ask an administrator, who sets the password by hand.

- Only an active account with a confirmed address gets a mail. Waiting, disabled and
  unconfirmed ones get none, and neither does an address without an account. The answer is
  always the same, as the request never looks at the accounts and the mail job decides.
- One address gets at most three such mails in an hour, counted apart from the sign-up mails.
  Above the limit nothing new is sent and the answer is the same.
- A link is valid for one hour from sending and works once. Opening it does not use it up, and
  a newer link leaves the older ones valid. Only the hash of its token is stored.
- Using a link ends every sign-in and every other link of the account in the same transaction
  and signs nobody in.
- Changing the password, an admin's reset, disabling the account and a changed address end its
  links too. Enabling the account again does not bring them back.
- The wait after ten [wrong passwords](#wrong-passwords) still applies after a reset.

## Project roles and the action matrix

A project role is one of three, ranked `viewer < editor < owner`:

| Role | Grants |
|------|--------|
| `viewer` | read the project and its networks, reports, runs; download its git history |
| `editor` | viewer, plus upload/register/rename/delete a network; create/save/restore/delete a report, map, chart or table; create/cancel/delete a run; start or continue an assistant session |
| `owner` | editor, plus rename the project, toggle `instance_visible`, delete the project |

Creating a project needs nothing beyond an active account — the caller becomes its
owner. The ladder resolves the role that governs a given
caller on a given project, in this order:

1. A non-`active` account holds nothing, full stop — status gates before role does.
2. An admin is always at least `owner`. Without an owner membership row the role
   comes from the instance capability (`via_admin=True`, see below), whatever
   lower row the admin holds.
3. For everyone else, an explicit membership row, if one exists, wins.
4. Absent a row, `instance_visible` opens a `viewer` role to every active
   user — but only while `sharing_instance_visible_enabled` is on (see Sharing
   settings below).
5. Otherwise, no role at all.

The `effective_role` and `via_admin` fields are stamped onto every project-bearing API response
so the frontend never re-derives them either.

Ownership lives only in membership rows — there is no per-project creator
column — so "who owns a project" is always a question about membership, never a
stored field. That also means content inside a shared project (a network, a report, a
run) carries no creator of its own, except that each version of a report, map, chart or table records its author: once multiple members can touch a project,
attributing a network to "whoever uploaded it" would need its own column and its own
lifecycle, which this phase deliberately doesn't add.

No account gets a project for free: creating a user (setup, self-registration,
admin-created users, the local-mode system user) leaves it with
zero projects, same as any other action that doesn't itself create one.

## Assistant sessions

A session is private to its creator, and reading it also takes a role on its project. Any role is enough. Without one, opening, streaming and renaming the session answer 404 and the session list omits it. Deleting it and cancelling its turn take no role, so a removed member can still clean up.

## Open streams

The run log stream and the session event stream outlive the request that authorized them, so
each checks again once a minute. The sign-in it was opened with must still be valid, belong to
the same user and hold a role on the project. Logout, a password reset, disabling the user,
removing them and deleting the project all end the stream, as does a check that fails. The check
does not count as use of the sign-in. A log stream ends without `event: done`. The browser
reconnects by itself and gets the ordinary refusal. A `?format=text` response is aborted, so the
client sees a failed download and has to start again.

## The assistant's Access

The assistant holds no credential of its own. The user's role on the session's project is re-checked on every tool call, so a role revoked mid-turn takes effect on the next call. On a fork, reading a run of a project it was forked from also needs a role on the project that holds the run. Without one the run reads as not found. The sandbox boundary is in [threat-model.md](threat-model.md).

## Deleting a user

Deleting a user refuses with 409 (`"User still owns N project(s)"`)
while the target still holds an ownership stake in any project — they are the sole
`owner` member of it. A user with no projects, or
whose owned projects all have a co-owner, deletes cleanly: their membership rows
disappear through the foreign-key cascade on the user, and so do every one of
their assistant sessions — that cascade follows the user, not the project, so an
assistant session the user held in a shared project goes with them. What does *not*
go: networks, reports and runs they created in a shared project stay in place, now
unattributed, since those tables carry no creator column for the delete to cascade
from.

An account that has used something refuses with 409 as well (`"User has usage history and
cannot be deleted"`). Any usage counts, also usage priced at zero. An account that only
holds credit (from sign-up, the monthly allowance or an admin) deletes cleanly, and its
credit goes with it. See [budgets.md](budgets.md).

## Instance visibility

`instance_visible` is a project's analogue of the old per-row public
visibility: when set, every active user gets a `viewer` role on it with no membership
row of their own (rule 4 above). Toggling it demands `owner`. Listings — the project
list and every facet that filters by project (network/report/run dropdowns) — show a
caller's memberships plus instance-visible projects, nothing more. This is deliberately *not* widened
for admins: the admin capability still reaches any single project by id, but it does not change what shows up in a bulk listing. An admin's
project list looks exactly like a member's until they open a specific project they
hold no membership on.

## Refusal semantics

| Status | When |
|--------|------|
| 401 | no authenticated caller at all |
| 403 | authenticated but `pending` or `disabled`, or an active `member` on an admin route (the id lookup runs after the admin check, so a member cannot probe which ids exist) |
| 404 | authenticated and active, but no role at all on the project (no membership row, not an admin resolving one, not instance-visible) |
| 403 | a role exists but ranks below what the action demands, raised by the service that performs the action |

The project lookups answer "may see" only: they run the ladder and never demand a minimum
role. Every action that writes checks its role itself, so the 403 `"You need the <role> role on this
project."` is the same sentence over HTTP and from the assistant.

A stranger — someone with no membership row on a private project — gets 404, not 403:
a refused project and a nonexistent one must be indistinguishable, or the response
itself would leak that the project exists. This is why the project, network, document and run lookups all resolve access through the
same ladder and raise the same not-found detail whether the row is genuinely missing or
merely invisible to the caller.

## Admin override and its audit event

An admin who resolves access to a project through the instance capability —
no membership row of their own, or a viewer or editor one — may do what their row
does not grant, and the ladder logs it as `admin.override`
(fields `actor_id`, `project_id`, `action`), except for a read (`GET`, `HEAD`, `OPTIONS`, or an agent tool call that writes nothing) on a project that
is already open to everyone *and* stays exempt from the audit: that exemption only
holds while `sharing_instance_visible_enabled` is on. With it off,
the ladder grants no implicit viewer from `instance_visible` at all (rule 4 above), so there is no such thing as "already open to everyone"
anymore — every admin `GET` on a project they do not own by membership is a genuine
override on something nobody else can see, and gets audited like any other action.
The two dedicated admin resource routes (`DELETE /admin/runs/{id}`,
`DELETE /admin/sessions/{id}`) go through the same ladder as writes, so they audit when
the admin holds no owner row on the project (`via_admin`). With an owner row they
delete without an audit line.

The row still decides what the admin's project list holds, so a project they have a
lower row on is listed with the role `owner`.

## Sharing settings

One server-only setting, on by default, gates instance-wide visibility:

- `sharing_instance_visible_enabled` (`PYPSA_APP_AUTH_SHARING_INSTANCE_VISIBLE_ENABLED`) — whether a
  project owner can turn on `instance_visible` at all. Off refuses the flag
  everywhere: `PATCH` on a project 422s (`"Instance-wide visibility is disabled on this instance"`) if it tries to turn the
  flag *on*, the ladder and the project listings stop granting or listing
  the implicit viewer role even on a row that still carries `instance_visible=True`
  from before the setting was flipped, and every response reports
  `instance_visible=False` regardless of what the row holds. Turning the flag *off*
  on a project is never refused.

An owner finds a person to add only by the full username or the full email address, in
any case. There is no match on parts and no setting for it. Text with `@` is compared
only to addresses, other text only to usernames, so an older username that looks like an
address is not found by name. An address finds an account only when it is confirmed (the
account was made by an admin or through the emailed link, or is the first admin); the
username finds it either way. Only active accounts are found.

## Membership management

Membership rows are written in one place; its five operations are exposed one-to-one,
all mounted under `/api/v1/projects/{project_id}`:

| Method & path | Minimum role (checked in the service) | Behavior |
|---|---|---|
| `GET /members` | viewer | List every membership row, owners first, then by join order. |
| `POST /members` | owner | Add a user at a given role. |
| `PATCH /members/{user_id}` | owner | Change a member's role. |
| `DELETE /members/{user_id}` | owner | Remove a member. |
| `GET /members/lookup?q=` | owner | Find the active user to add by full username or confirmed email address. Answers `{"user": …}`, `null` for nobody, with the email only when it was searched by. |

An owner may act on their own membership row — change their own role, remove
themselves — subject to the same rules as acting on anyone else. Refusals:

| Status | Detail | When |
|---|---|---|
| 404 | `"User not found"` | Adding a member with a `user_id` that matches no user. |
| 409 | `"User is already a member"` | Adding a member with a `user_id` that already has a row. |
| 404 | `"Not a member"` | Changing the role of or removing a `user_id` with no membership row. |
| 409 | `"A project needs at least one owner"` | Changing a role or removing a member would leave a project with zero owner rows (the last-owner rule). |

The last-owner rule is a live count, not a cached flag: both operations
count current owner rows before acting, so it also catches the case where the
caller is demoting or removing themselves as the sole remaining owner. Both lock
the owner rows before counting them, so when two owners leave at the same moment, the
second request waits for the first and then gets the 409.

## Compute backend access

One list decides which compute backends a user may run against, and both the listing route
(`GET /api/v1/runs/backends`) and run creation (`POST /api/v1/runs/`) use it rather than
querying backends directly:

- An admin gets every active backend, restricted or not — the instance capability
  bypasses the restriction the same way it bypasses project membership.
- A non-admin gets every active backend whose allowlist names them, plus every active
  backend that is not `restricted`. The flag alone closes a backend: a restricted one
  with an empty allowlist is for admins only, so deleting its last listed user opens
  nothing.
- In server mode a backend from the backends file starts restricted, and the built-in
  `local` backend starts open. An admin changes either under Admin, Backends, and the
  choice survives restarts. In local mode every backend starts open.
- Under open sign-up (server mode with registration on and approval off) anyone can
  become a member, so an unrestricted backend other than `local` still admits only
  admins and listed users. `local` can stay open because open sign-up is
  refused unless its runtime is `microvm` or `disabled`. A change to the sign-up
  settings applies to the next launch, which checks a queued run again
  ([runs.md](runs.md#capacity)); only runs already running go on.
- Picking a backend (a `backend_id` on the human route, a name on the assistant's
  backend and run tools) that the caller's list doesn't contain 403s
  with `"You don't have access to the requested backend"`, whether that's because the
  backend is inactive, doesn't exist, is restricted without listing them, or is closed
  to them under open sign-up. A caller with no backend at all
  gets a 503 that says so instead.

An admin sets the flag and the allowlist together through
`PUT /api/v1/admin/backends/{backend_id}/allowlist` (body fields `restricted` and `user_ids`,
both required), which replaces both atomically: an unknown id 404s before anything is
written, and of two overlapping saves the last one wins as a whole. An open backend keeps
the list it is sent, so closing it again restores the same users.

## Audit events

Every client-relevant security event goes through one logger, `pypsa_app.backend.services.access.audit` (INFO level, `event` doubles as the log message).
Six events, each carrying `actor_id` plus the fields below:

| Event | Extra fields |
|---|---|
| `member.added` | `project_id`, `subject_id`, `role` |
| `member.role_changed` | `project_id`, `subject_id`, `role`, `old_role` |
| `member.removed` | `project_id`, `subject_id`, `role` |
| `project.visibility_changed` | `project_id`, `instance_visible` |
| `admin.override` | `project_id`, `action` |
| `backend.allowlist_changed` | `backend_id`, `restricted`, `added`, `removed` |

`subject_id` is the user a membership change was applied to (as opposed to
`actor_id`, who made the change); `added`/`removed` on `backend.allowlist_changed`
are comma-joined user ids, and its `restricted` is the flag after the change (`true` or
`false`). `project.visibility_changed` is emitted only when the flag
actually flips, and `backend.allowlist_changed` only when the flag or the set actually changed. The
five project-scoped events (everything but `backend.allowlist_changed`) always carry
`actor_id` and `project_id`; `backend.allowlist_changed` carries `actor_id` and
`backend_id` instead, with no `project_id`.

## Local mode

There are no accounts or logins. Every API request needs the token of the current start (see
[threat model](threat-model.md#local-mode)), and whoever has it acts as the `system` user. The token
keeps out other accounts on the computer and other web pages, but not processes of the same account,
root, a server of another account on another `localhost` port that the user visits, or someone
reading the unencrypted traffic of a `--unsafe-network` bind. The synthetic `system` user is created
at boot with `role=admin, status=active` and is the only account there is, so no role badge or visibility
control has anything to distinguish. The admin router is not mounted at all — the
system user is an admin, so a separate admin surface would
have nothing to gate.
