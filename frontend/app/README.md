# pypsa-app frontend

React + TypeScript SPA, built by Vite into `src/pypsa_app/backend/static/app`, from where the
API container serves it. `npm run dev` serves the app with hot reload during development;
`npm run build` is what ships.

```
npm run build   # tsc -b && vitest run && vite build
npm test        # vitest only
npm run format  # oxfmt
npm run lint    # oxlint, incl. @shadcn/lint and design/banned-classes, then knip (unused files and exports)
```

Regenerate `src/lib/api/schema.d.ts` with `make api-types` from the repo root, enforced by
prek and CI. The generator is pinned in `codegen/`, its own package because it needs
TypeScript 5.

## The shape of the app

Almost every screen is an ordinary routed page inside `shell/AppShell.tsx`: a rail of icons
on the left (below `md`, a slim bar above), the routed page beside it. Networks, runs, projects, settings and admin
are all just pages, declared in one route table in `src/App.tsx`.

The exception is the workspace, the app's one tabbed surface, mounted under
`/projects/:projectId/*`. There the shell reads:

```
rail | assistant column | stage (1 to 3 groups)
```

The rail, the phone bar, the sidebar drawer, the project switcher and the command palette belong to the shell (`src/shell/`); `App.tsx` is the route table only. `workspace/WorkspaceFrame.tsx` owns the
assistant column and the stage as two resizable columns, each a card on desktop. On desktop the column stands alone
while no tab is open, and beside a stage it can be hidden (⌘J). `workspace/` remembers how wide the two sit,
so a reload restores the frame the user left. Below md the stage and the column swap, an empty stage shows Home, and
only a fresh project with no networks, runs or reports shows the column alone. `/projects/new` mounts
the same shell with no project: a blank assistant column whose first send creates the project.

`src/workspace/` is the engine of that surface; `src/shell/` is the chrome (`RootLayout`,
`AppShell`, rail, phone bar, sidebar drawer, command palette, dialog host, shell store). Each
library kind declares an `explorer` entry on its `kind.ts`. The Explorer view (`features/library`) and the palette's
entity commands iterate those kinds and read one shared listing (`features/library/use-project-listing.ts`).

**Tabs** are the artifacts worth editing side by side, and there are three kinds: `network`,
`report` and `run`. Each kind is one `features/<kind>/kind.ts`, registered in the one table
`workspace/kinds.ts`. `workspace/layout/store.ts` is the source of truth: one layout per
project, a row of 1 to 3 groups, with undo. The URL is a projection of the active project's layout (`#v2/...`, encoded by
`workspace/layout/codec.ts`), maintained by `workspace/UrlSync.tsx`, which is the only code that
writes the router from the store. There are two doors: `tabHref` (`workspace/codec.ts`) for
anything a user may middle-click or copy, and `openTab` (`workspace/actions.ts`) for programmatic
opens. Content reads *its own* tab through `useTabEntry`/`useTabField` (`workspace/hooks.ts`),
never "the active tab", so the same component works in every group.

`workspace/stage/Stage.tsx` lays out the groups as one resizable row, and `stage/Group.tsx`
pairs a strip of `Pill`s with the active tab's kind `content` (`stage/GroupBody.tsx`), which renders a
`TabPage`. Side by side within a group is a Compare tab (`features/compare`).

Start at `src/workspace/kinds.ts` and `src/workspace/WorkspaceFrame.tsx` — between them they
explain most of the shell.

## Directories

| Path | Holds |
|---|---|
| `src/components/ui/` | Base UI primitives (Base UI + Tailwind), no domain knowledge |
| `src/workspace/` | The one tabbed surface: kind table, layout store and codec (`layout/`), URL sync, stage of groups and pills (`stage/`), tab page |
| `src/shell/` | App chrome: `RootLayout`, rail, phone bar, sidebar drawer, project switcher, command palette, dialog host, shell store |
| `src/components/` (root) | Widgets shared across features — list controls and rows, confirm dialog, error boundary |
| `src/features/<domain>/` | One domain each: its pages, its panels, its dialogs |
| `src/lib/stores/` | Zustand stores and the hooks that read them. `auth.ts` is the session and capability source of truth |
| `src/lib/` (root) | Leaf utilities — formatting, keys, small hooks. Imports nothing from the app |
| `src/lib/api/` | `client.ts` is the HTTP boundary, `queries/` the cached reads and writes (barrel `index.ts`, one file per domain, each `lib/api/queries/<domain>.ts` exports its own key factory, `shared.ts`) |
| `src/lib/registry/` | Static PyPSA knowledge: component specs, carrier colours |

What a user leaves in the browser is stored per user. `lib/user-storage.ts` suffixes the key with the id of
the user the document is bound to (`pypsa-layout:<user id>`, or `local` when auth is off). `AuthProvider` binds
it before anything renders as signed in and reloads the document when the signed-in user changes,
in this tab or another (`pypsa-signed-in-user` tells the other tabs). If the user cancels that reload, a notice
covers the page and no write goes out until `/auth/me` confirms the bound user. Before the bind, reads give null and writes do nothing.

| Stored | Keys |
|---|---|
| Per user, stores | `pypsa-layout` (`workspace/layout/store.ts`), `pypsa-sidebar` (`shell/store.ts`), `pypsa-assistant-sessions` (`features/assistant/sessions.ts`), `pypsa-file-chooser` (`features/projects/file-chooser.ts`) |
| Per user, raw | `pypsa-assistant-turns`, `pypsa-feedback-draft-sent:<draft id>` |
| Per user inside one blob | `pypsa-shortcuts` |
| Per device | `pypsa-signed-in-user`, `pypsa-theme`, `pypsa-basemap`, `pypsa-version-cache`, `pypsa-cols-*` (one per table, suffixed by the caller's own storage key) |

A new store that holds user data uses `persistedPerUser` and calls `rehydrateOnBind` right after its creation.
There are no versions and no migrations: a stored blob is parsed and what does not validate is dropped
(`workspace/layout/persistence.ts`). The unsuffixed keys from before are deleted at the bind and never read.

`lib/storage.ts` is the one sanctioned direct-`localStorage` path (`readString`/`writeString`/
`readJson`/`writeJson`): raw `localStorage` throws in a private window or on a full quota, so these
helpers catch that and degrade to `null` / a no-op. User data goes through their `readUser*`/`writeUser*`
counterparts in `lib/user-storage.ts`; zustand's `persist` is the other sanctioned path, for per-device stores.

`features/networks/map` and `features/networks/tables` are the two sections of a network tab, declared in
`features/networks/kind.ts`, rendered by `features/networks/sections.tsx` and `workspace/TabPage.tsx`,
the section stored on the tab as `section`. `features/networks/map/fields.ts` declares the map's URL fields.
`features/networks/map` reads four endpoints under `GET /projects/{id}/networks/map`: the bare path for
geometry, `map/snapshots` for the snapshot axis, `map/sources` for the catalog of statistics and
attributes the record can show, and `map/values` for one source's values per bus or branch, per step
when it varies in time.

`features/map/layers` is the layer-type registry under the project Map tab and the Open on map dialog.
`contract.ts` declares a `LayerType`: a zod `params` schema whose `parse({})` gives the defaults, `load` (the
query options), `build` (data, params and time to a scene, bounds, legend and hover), and optionally `pickMode`,
`timeAxis`, `Controls` and `Inspector`. A `LayerInstance` is `{id, type, source, params, visible, opacity}`.
`registry.ts` is the only file that lists the types; `resolveLayers` turns an ordered instance list and its
`useLayerStates` into one engine group per layer, merged bounds and `routeHover`. To add a type, write its
`LayerType` in a new file here and add it to the `createRegistry` list in `registry.ts`.

The report is a Tiptap document: `features/reports/doc/` holds the editor extensions
(`chart-node.ts`, `row-node.ts`, `callout.ts`, `code-block.ts`, `entity-ref-node.ts`,
`opaque-block.ts`, `highlight.ts`, `extensions.ts`, `editor.ts`) and the markdown round trip.
`ChartNodeView.tsx` renders a chart directive as a live `ChartFrame`, and `use-report-doc.ts` owns the debounced save and the 409 that means someone else
saved first.

## Conventions

- Every backend call that wants caching goes through `lib/api/queries/`; its barrel's header names
  the few deliberate exceptions.
- `lib/` root and `lib/registry/` are leaves: they import nothing from `lib/stores/` or `features/`.
  `lib/api/` is the one exception and it is deliberate — it is an orchestration layer, so a delete
  can close the tab that pointed at the deleted thing and a background task can report progress.
- `lib/api/schema.d.ts` is generated from the backend's OpenAPI document. Never edit it, and
  prefer its types over hand-written duplicates.
- Errors from writes surface through `showApiError`; failed reads render inline via
  `ErrorState`, so a dead backend never reads as "nothing here yet".
- Cross-feature dialogs are requested through `stores/dialogs.ts` and hosted once in
  `shell/AppDialogs.tsx`, so a feature never imports another feature's dialog.
- Imports go downward only, checked by `src/test/structure/layers.test.ts`: `lib`/`hooks` < `components`
  root, `ui`, `chart` < `components/map` and `stores` < `workspace` (with `workspace/references`) < `features` < `shell` <
  `App`/`main`. Deep feature paths (`@/features/<domain>/...`) appear in four files only: `App.tsx`,
  `shell/AppDialogs.tsx`, `workspace/kinds.ts` and `features/networks/sections.tsx`. `workspace/kinds.ts` is the one upward
  edge, to `features/<kind>/kind.ts`.
- A `*.test.ts` runs in Node without a document. Name it `*.dom.test.ts` when it needs one, a
  `*.test.tsx` always gets jsdom.
- Run state is worded and coloured in one place: `components/run-status` with `lib/run-status`.
- Fast Refresh: component files export only components; constants, hooks and helpers live in sibling
  `.ts` files (`ui/*-variants.ts`, `reports/use-report-doc.ts`, `workspace/section-context.ts`).
