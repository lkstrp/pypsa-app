# frontend/DESIGN.md

Rules for anyone touching `frontend/`. Paths are relative to `frontend/app/`. Each rule cites the file that
defines or exemplifies it. The reference is the design canvas, <https://scratch.home.lkstrp.de/pypsa-app/design/>;
the boards named below are its screens.

Three tiers, each built only from the one before:

1. Tokens: every colour, shadow, radius and type size, in `src/tokens.css` and `src/index.css`.
2. `ui/` variants: every look a board needs is a named `cva` variant in `src/components/ui/`.
3. Screens compose variants and own layout only (spacing, flex, grid, width). They do not restyle surfaces.

## 1. Tokens

- Fonts: `--font-sans` system stack, `--font-mono` JetBrains Mono Variable (`src/tokens.css` `@theme inline`).
  No other font in chrome; chart text is IBM Plex Sans (`features/charts/compilers/theme.ts`).
- Type scale, app chrome, named `--text-*` tokens in `src/tokens.css`, never `text-[13px]`: 11 (`text-2xs`), 12
  (`text-xs`), 12.5 (`text-caption`, pill and table), 13 (`text-panel`, body), 13.5 (`text-thread`, assistant
  text, line-height 1.5), 14 (`text-section`, h2 at 600; `text-sm` stays the plain body size), 16
  (`text-dialog`, dialog heading), 20 (`text-title`, page h1: 600, -.01em). 24 / 700 (`text-2xl font-bold`) is
  the auth h1 only, plus the New project hero heading (24 / 600, `NewChatComposer.tsx`). No `text-base`, `text-lg`, `text-xl` in chrome. A new token is also registered in `cn`
  (`src/lib/utils.ts`: `FONT_SIZE_TOKENS`, `SHADOW_TOKENS`), or tailwind-merge reads `text-<name>` as a
  colour and drops the wrong class.
- Type scale, report document only: 32px title, 20px H2, 16px H3, 15px body at 1.6 line-height,
  set directly in CSS rather than the Tailwind scale above (`.report-title`,
  `.report-doc .ProseMirror h2`/`h3`/`p` in `src/index.css`).
- Weights: `font-semibold` page titles, `font-medium` emphasis and headers, regular body. Hierarchy descends
  in weight and tone, never in size alone. `font-mono text-xs` for paths, ids, logs (`features/runs/detail/LogPanel.tsx`).
- Spacing: Tailwind 4px grid only. No arbitrary `[Npx]` sizes; `h-[22px]` is `h-6`, `[35px]` is `h-9`.
  Page container `px-6 py-10 gap-8` (`features/projects/ProjectsListPage.tsx`), sections `gap-8`, inside a
  block `gap-2` to `gap-4`, toolbars `px-3 py-1.5` (`workspace/Toolbar.tsx`).
- Radius: tokens in `src/tokens.css`: `--radius-control` 8px (button, pill, input), `--radius-surface` 12px
  (pane, dock, popover), `--radius-dialog` 16px (settings dialog, composer), `--radius` 10px (base of the `rounded-*` scale). The
  default Card is `rounded-2xl` (24px); `surface` and `pop` cards take `--radius-surface`. Badge and
  skeleton 6px, `kbd` 5px, chip 999px (plain values, not tokens). Only `ui/` uses the named tokens (`rounded-(--radius-*)`); the
  `radius-token` design-lint rule rejects them elsewhere. Nesting rule: outer = inner + padding.
- Shadows, tokens in `src/tokens.css`: `--pane-shadow` is the shared edge of pane, dock and command bar (a 1px
  ring plus a faint drop in light mode, the ring alone in dark). `--pop-shadow` is one shadow for popover, menu,
  dialog and palette, over `--scrim` (see §3 Overlays). Utilities `shadow-pane`, `shadow-pop`; the composer's
  `shadow-composer` composes with its ring (`src/index.css`).
- Tab strip rules are inset, casting nothing: `shadow-tab-active` (primary top rule) and `shadow-tab-unseen` (warning top rule plus inset glow, outranks the active rule; the flagged tab keeps its
  normal text colour), defined in `src/index.css`.
- Z-index: one named scale outside `ui/`, utilities in `src/index.css`, merged by `cn()` (`z` group in
  `src/lib/utils.ts`); the lint message sends bare `z-N` here. Levels, lowest first:
  - none: DOM order. An element that only needs to paint above unlifted siblings gets no z utility (the
    loading spinner overlay in `features/networks/map/NetworkPreview.tsx`).
  - `z-raised`: lifted within its component: pinned body cells, controls above a stretched link, the map
    widget frame, timeline sticky headers.
  - `z-sticky`: sticky headers, the map control stack.
  - `z-pinned`: a pinned cell that must beat a sticky header (the table corner).
  - `z-overlay`: a cover over a pane or region: split-drop highlight, tab-strip drop indicator, report table
    of contents.
  - `z-50`: portalled `ui/` surfaces, the ceiling. It has no name and nothing outside `ui/` reaches it; stock
    `ui/` internals at z-10 and z-20 are accepted as shipped.

  A component using more than one named level puts `isolate` on its root, and the pane wrapper is isolated,
  so a level only competes with its siblings (`features/networks/tables/TablesView.tsx`,
  `workspace/stage/PaneBody.tsx`).

- Palette: semantic tokens only, no primitive layer (`:root` and `.dark` in `src/tokens.css`). `primary` (brand
  green) is the one saturated UI colour; status colours are `success`, `info`, `warning`, `destructive`.
  Dark steps, lightest last: `--ground` .14, `--background` (pane, dock, command bar) .205, `--card` and
  `--popover` .235. The active pill is `--accent`.
- Run status maps onto Badge variants: QUEUED `secondary`, RUNNING `info`, COMPLETED `success`, FAILED
  and CRASHED `destructive`, CANCELLED `muted` (`components/run-status.tsx`).
- Dark mode: `.dark` class (`@custom-variant dark`, `src/lib/theme.ts`). Every surface is a lighter
  tone of the dark ground, never a light card. Saturated hues only through the lower-chroma dark tokens.
- Icons: lucide only (`components.json`), colored by `currentColor` or `text-muted-foreground`. Colored
  icons only for status through the status tokens, except the study-topic tile glyphs (`features/assistant/topic-icons.tsx`, two-tone: `currentColor` plus one `chart-N` accent). `size-4` in buttons, `size-3.5` in cells, `size-3` in
  xs controls.

## 2. Layout and hierarchy

- Shell: the `Rail` beside a column of title bar slot and routed page, all on `bg-ground`, a step darker than `bg-editor`; the assistant column paints nothing and inherits it. Board `shell-layout` on the canvas, <https://scratch.home.lkstrp.de/pypsa-app/design/#b=shell-layout>; the other `shell-*` and `over-*` boards cover each state below.
  - Rail: a floating dock, `nav[aria-label=Rail]`, of `Button variant="dock"` entries on a Card `surface`; the account avatar and settings sit at its foot (`shell/Rail.tsx`). Library and Activity open as Card `pop` flyouts beside it.
  - Title bar (`shell/TitleBar.tsx`): 40px and borderless, with the project switcher, the command bar (`Button variant="command"`, `shell/CommandPalette.tsx`), undo, redo and On stage on a project, the page title on a global page. On `md` and up the assistant column is always there. Below `md` the rail gives way to a top-left `MobileMenu`, the stage shows only the default target pane and the title bar carries the stage/assistant toggle.
  - Pane (`workspace/stage/Pane.tsx`): a Card `surface`, `--radius-surface`, with the transparent gaps between panes as the resize handles, `--stage-gap` wide, lit with a primary line on hover, drag and drop-over (`workspace/stage/Stage.tsx`). Its header is `Tabs variant="pill"` and four slots: the tab strip, then the "Add a tab to this pane" plus, split right and the more menu. Tabs that do not fit collapse into an "N more" pill that opens the tab list.
  - A pane is never empty: closing its last tab removes it, and a project with no tab shows the empty stage (`data-empty-stage`, home) in a card with a 38px header holding an active Home pill and the + button. A fresh project with no networks, runs or reports and no tab shows no stage at all: the assistant column alone, until a tab opens (`workspace/chat-only.ts`). A tab whose surface is gone shows the missing state ("This <noun> no longer exists", Close tab); a failed read shows the error state ("Could not load this <noun>", Retry, Details) (`workspace/stage/PaneState.tsx`). Both keep the layout.
  - The `wide:` breakpoint (`--breakpoint-wide`, 1600px) carries the 1920 board values, such as the home column cap and the palette height; everything below it uses the 1280 values.
  - Pages render in `Outlet` and own their scroll (`h-full overflow-y-auto`). `body` never scrolls.
- Global page: `GlobalPage` (`components/global-page.tsx`), a `surface` card filling the stage on the ground. Its body scrolls and is centred with `18px 22px` padding, capped at 920px with 28px top (`projects`) or 1152px with 10px top (`admin`); `center` centres one block both ways (404, access denied). `GlobalPageHeader` is the h1 (`text-title`), a muted description 3px below and the right-aligned actions. `ListShell` is that header over the list. A tab's `NotFound` renders without the card; the catch-all route passes `framed`.
  Header row `flex flex-wrap items-end gap-4`: `h1.text-title` + one-line
  `p.text-sm.text-muted-foreground` left, actions right (`ProjectsListPage.tsx`). Admin `max-w-6xl`.
- Tab pane: `flex h-full flex-col` > `SectionBar` (`workspace/SectionBar.tsx`, `h-8`, `text-panel`, scrolls sideways with a trailing fade, rendered only when a kind has more than one section) >
  the active section's `Toolbar` (`workspace/Toolbar.tsx`, left and right clusters, `px-3 py-1.5`) > body,
  assembled by `workspace/TabPage.tsx` from the kind's descriptor. A section has its own toolbar, body and
  the `section` URL field; anything that switches rendering inside a section is a toolbar control
  (`features/runs/detail/ConfigTab.tsx`), never a second bar; one item's detail is a sheet addressed in
  the URL (`features/runs/detail/JobSheet.tsx`); the tab strip names the entity, so no pane repeats it.
- Settings is a dialog, not a page: a section list
  in a 14rem column (`grid-cols-settings`) beside a scrolling pane (`features/settings/SettingsDialog.tsx`,
  panes in `panes.tsx`).
- Containers: white space groups, surfaces emphasize. One `Card` per view at most, and only around a table
  or a floating panel. No card inside a card, no bordered section wrappers.
- Metadata: one `·`-separated `text-xs text-muted-foreground` line (`features/runs/detail/RunMetaLine.tsx`).
- Metric blocks (reports, run overview): label `text-xs text-muted-foreground`, hero number
  `text-2xl font-semibold tabular-nums`, one context or delta line, one metadata line, left-aligned. No
  sparkline without an axis.
- Key/value: `dl.grid.grid-cols-[auto_1fr].gap-x-6.gap-y-1.5.text-sm`, `dt.text-muted-foreground`
  (`features/settings/panes.tsx`).
- Actions per view: one `default` Button, `outline` secondaries, `ghost` tertiaries, at most three visible
  in a header or an alert, the rest in a `DropdownMenu` overflow (`ProjectsListPage.tsx`).
- Progressive disclosure over density: advanced options behind `Collapsible`, details behind the
  row menu, never all at once.
- Text alignment: left. Centered only for single-line titles in `Empty` and auth cards, plus the New project hero heading and topic-tile titles (`NewChatComposer.tsx`, `TopicTiles.tsx`).
- Responsive: only `md` and `lg` breakpoints (`hidden md:table-cell`, `hidden lg:table-cell` in
  `ProjectsListPage.tsx`). Every page is usable at 768px.

## 3. Components

- shadcn only, style `base-nova` on Base UI, neutral, lucide (`components.json`), from `src/components/ui/`.
  The inventory is the directory itself.
- Shared widgets live in `src/components/` (list controls and rows, skeletons, `ConfirmDialog.tsx`) and
  `src/workspace/` (`SectionBar.tsx`, `Toolbar.tsx`, `TabPage.tsx`). Look there before building one.
- A new `ui/` primitive only when no variant of an existing component fits (`Surface`, `Swatch`, `AuthPanel`). Otherwise add via the shadcn registry. Never edit `ui/` files
  beyond authoring variants (`*-variants.ts` plus the prop pass-through in the component); override
  structural primitives with `className` or `[data-slot]` rules in `src/index.css` (input-fill block at its end).
- Variants, one per look. Each has an example board on the canvas (board id in brackets). Add a look as a
  variant here, never as classes on a screen:

  | Component   | Variant                                        | Look (example board)                                                                                                                                                                                                           |
  | ----------- | ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
  | Card        | `surface`                                      | `--background`, `--pane-shadow`, `--radius-surface`, overflow hidden. A global page is one filling the stage (`shell-layout`)                                                                                                  |
  | Card        | `pop`                                          | `--card`, `--pop-shadow`, `--radius-surface`. Popover-like content slots share its `--pop-shadow` and `--radius-surface` through the `[data-slot]` block in `src/index.css`; dialog radii are in §3 Overlays (`over-switcher`) |
  | AuthPanel   | (one)                                          | `--muted` right half of the signed-out pages, hidden below `lg`; the large logo inset 96px, `object-contain` (`auth-login`)                                                                                                    |
  | AuthForm    | (one)                                          | Form column of the signed-out pages: 5px label gap, 10px input indent, page-coloured dark fills, `text-xs` hints (`auth-login`) |
  | Tabs        | `pill`                                         | 26px, `0 9px`, `--radius-control`, 12.5px. Inactive muted, active on `--accent`. `data-preview` is italic; `data-more` is the 11px "N more" pill, 18px high, radius 999, on `--accent` (`shell-tabs`, `global-admin-users`)               |
  | Tabs        | `nav` (vertical)                               | 30px. Active on `--background` with `--pane-shadow`; the list sits on `--ground` (`over-settings-general`)                                                                                                                     |
  | Button      | `dock`                                         | 28x28, `--radius-control`. Idle muted. Hover foreground 8%; current (Home while the home or the empty stage shows) is primary 14% with primary text (`shell-home`)                                                                                                                        |
  | Button      | `solid`                                        | `--foreground` fill, `--background` text, fades to 85% on hover. The composer's Stop, a filled square in a 30px pill (`asst-working`)                                                                                          |
  | Button      | `send`                                         | the `default` primary fill that stays at full strength while disabled, so an empty composer's Send does not dim (`asst-idle`)                                                                                                  |
  | Button      | `link-destructive`                             | destructive text, underlined, no fill, for an action inside an error line (`asst-thread-parts`)                                                                                                                                |
  | Button      | `command`                                      | 380x28, `--radius-control`, `--background`, `--pane-shadow`, `0 9px`, muted placeholder, `Kbd` on the right (`shell-home`)                                                                                                     |
  | InputGroup  | `composer`                                     | `--radius-dialog`, `12px 10px 8px 14px`, `--card`, `shadow-composer`. Disabled: keeps `--card`, takes `--pane-shadow`; placeholder at opacity .7, the button row at .5 and Send at .45 (`asst-gate`)                           |
  | Item        | `bubble`                                       | `--muted`, radius 16, `7px 12px` (`asst-working`)                                                                                                                                                                              |
  | ItemMedia   | `tile`                                         | 28x28, radius 8, `--muted` fill, muted-foreground `size-4` glyph; a card's leading icon (`asst-thread-parts` chart reference)                                                                                                  |
  | Item        | `row`                                          | `6px 12px`, gap 9, `--accent` when current (`over-switcher`)                                                                                                                                                                   |
  | Skeleton    | `ground`                                       | `--foreground` at 9%, radius 6, for bars on the ground (`asst-loading`)                                                                                                                                                        |
  | EmptyMedia  | `round`                                        | 36px, `rounded-full`, `--foreground` at 7%, muted-foreground `size-4` glyph; the icon of a column empty state (`asst-gone`, `asst-gate`)                                                                                       |
  | ToggleGroup | `segmented`                                    | `--ground`, radius 10, padding 2. Active on `--background` with `--pane-shadow` (`over-account`)                                                                                                                               |
  | ChoiceMark  | (component)                                    | 14px `aria-hidden` radio (round) or checkbox (rounded square) of an ask row. Checked: primary fill with a check. Unchecked: `--muted-foreground` border (`asst-ask-inline`)                                                    |
  | Toggle      | `chip` (`shape="pill"`)                        | radius 999, 12px, on state on `--accent` (`asst-idle`, `shell-activity`)                                                                                                                                                       |
  | Badge       | `success`, `destructive`, `warning`, `outline` | radius 6px, 11px text (`global-admin-runs`)                                                                                                                                                                                    |

  `Swatch` (`ui/swatch.tsx`) is the 7px, radius-2 legend square; the colour comes from `chartPalette`
  (`global-admin-usage`).

  `Kbd` `code` (`ui/kbd.tsx`) is a typed phrase: mono, radius 4, `--muted`, selectable. `Swatch`
  `carrier` is the 10px square with a hairline `foreground` 10% border, for carrier identity.

  Looks of files without a board sit on existing parts, one variant per look:
  - `Card` `outline`: radius 8, 1px border, no padding or gap. `embed`: the same on `--card` with `--border`
    (chat cards). `well`: radius 6 on `--muted` (a mono list).
  - `Badge` `chip`: border, `--card`, `--accent` on hover (monitor and run chips; link, button or span through
    `render`). `tag`: `--foreground` fill, `--background` text (capture labels).
  - `Button` `tile`: dashed border, `--muted` hover, radius 4 at `default` size (the add-tile). `knob`:
    `--popover`, 1px `--border` ring, `--muted` hover, used as `shape="pill"` `icon-xs` (remove on a thumbnail).
  - `Card` `tile`: radius 6, 1px border on `--card` (the data card). `slot`: top radius 6 on `--muted` 40% (its figure
    slot). `code`: radius 6, 1px border on `--surface-low` (a log or shell command). `log`: top hairline on
    `--surface-low`, no radius (the log panel). `band`: top and bottom hairlines on `--muted` 20%, overflow hidden
    (the job peek). `fault`: radius 6 on `--destructive` 5% (a job error message).
  - `Input` `command`: the `Button` `command` look on a typed field, no border, `--background`, `--pane-shadow` (the
    library search, through `SearchInput`).
  - `Item` `option`: radius 4, `4px 6px`, gap 8, `--muted` on hover (a checkbox row in a popover).
  - `Table`: `TableHeader` `sticky` pins at the top on `--card` over `shadow-header-rule`; `TableRow` `canvas` is a
    row on the page background, `--accent` while `aria-current`, with `PINNED_CELL_CANVAS` for its pinned column.
  - Hairlines are `Separator`; a library group header is an `Item` `row`.

  `Surface` (`ui/surface.tsx`, any element through `render`) holds the looks nothing else carries:
  `round` (radius 8), `edges` (top and bottom hairlines, transparent until `data-overflow`, the dialog body),
  `thumb` (radius 4, border, `object-cover`), `drop` (radius 4, 2px dashed border on `--popover`) and `capture`
  (radius 4 with `shadow-capture-dim`, the screen-capture cut-out) `reference` (radius 4 on `--muted`, `--accent` on hover, the inline reference chip), `tray` (radius 6 on `--surface-low`, `--card` in dark when `data-tone=ground`, the topic-tile tray) and `tile` (radius 4, transparent border, list hover, `--accent` with a ring border while `aria-pressed`, a topic tile).

  `Timeline` (`ui/timeline.tsx`) draws the run timeline: `TimelineLabel` (hover and pressed `--muted`),
  `TimelineBar` (status fill, outline when `cached`, ring when `selected`), `TimelineHeader` and `TimelinePeek`
  (on `--background`), `TimelineTrack` (left hairline) and `TimelineLine` (`tick` or dashed `failure`).

  Button sizes: `default` 28px (`0 11px`, `--radius-control`), `sm` 24px (`0 8px`, 12px), `lg` 36px (auth and
  full-width buttons); icon sizes follow. Stat tile, skeleton, `Kbd`, `Empty` and `Table` take token changes
  only.

- Structure rule: surface styling (background, border, shadow, ring and radius classes) lives in `ui/`.
  `src/test/structure/surfaces.test.ts` fails on it in any other source file outside `lib/` and `test/`, unless the file is listed in
  `SURFACE_DEBT`. The list is debt: phase 2 (shell, workspace, stage) empties its entries, phases 3 (assistant)
  and 4 (global pages, shared non-`ui` components) are done, and an entry whose file is clean fails as stale.
  Renderer contents (map, charts, reports) wait on their own issues. The two files with a radius debt, `Stage`
  and `Pane`, carry an `.oxlintrc.json` override of `radius-token` until phase 2. A new screen never adds an
  entry.
- Button, IconButton, Badge, Tabs and Toggle take their look from variants only: `no-restyle` denies
  color, typography, shape, effects and motion classes on them, leaving spacing and layout.
- Button variants beyond shadcn's: `muted` (ghost with muted text), `inverse` (hover for icons on a
  `primary` fill), `danger` (solid red, the action of a destructive confirm only; row actions keep the
  tinted `destructive`), `shape="pill"` (`rounded-full` at any size; the Toggle chip uses it too). `outline` pins `text-foreground`, so it
  never inherits a parent's color. Compact text is `size="xs"`, not `text-xs` (`ui/button-variants.ts`).
- Toggle takes the same `shape="pill"` (`ui/toggle-variants.ts`). A form choice of two or three short
  options is a `ToggleGroup variant="segmented"` at its natural width, never stretched
  (`features/admin/dialogs.tsx`); more options take a Select.
- Badge: `size` `sm`, `default`, `lg`; status tones `info`, `success`, `warning`, `muted`
  (`ui/badge-variants.ts`).
- Status, attention, counts are drawn apart, so none reads as another:
  - Count: a plain number of items is muted `tabular-nums` text, never a pill.
  - Live state (in progress, changing without the user acting): the glyph from `components/run-status.tsx`
    in its status colour, optionally followed by a muted count, with a `Tooltip` saying it in words. It
    clears when the state ends, not when the user opens something (`features/library/LibraryRow.tsx`).
  - Not yet seen: `UnseenDot` only, and it clears when the user opens the item.
  - Filled Badge: always carries a word (a category, a role, a status with glyph and label). A bare number
    in a filled pill reads as "unread", so it is never used.
- Button states: default, hover, `active:translate-y-px`, loading (`Spinner` or `Loader2 animate-spin`
  inside, button disabled), disabled, `aria-disabled` (dimmed but still hoverable, for a tooltip
  explaining why), focus ring in `primary`, offset 2px on the `default` variant (`ui/button-variants.ts`). Dialog footer buttons `min-w-24`.
- Reveal-on-hover lives on a row-owned wrapper around the button (`opacity-0 group-hover:opacity-100`),
  never on the button (`workspace/stage/Pill.tsx`).
- Tooltips on every icon-only button. A button bound in `src/lib/keys.ts` shows its shortcut with `Kbd`
  in the tooltip (`shell/CommandPalette.tsx`).
- Loading: `PageSkeleton`, `TableSkeleton`, `DetailSkeleton` match the shape they replace
  (`components/skeletons.tsx`). `Spinner` renders after a 150 ms delay (`ui/spinner.tsx` `delay` prop).
- Empty: a 36px round `EmptyMedia variant="icon"`, a 600 title and muted text; `Empty` + `EmptyHeader` + `EmptyTitle` + one `EmptyDescription` sentence of at most
  40 characters (one line at 375px at `text-sm`) + at most one CTA in `EmptyContent`, present only when an
  action from here ends the empty state; `border-0 py-0` inside a table (`ProjectsListPage.tsx`,
  `components/NotFound.tsx`); inside a tab or board, `border-0` and top-aligned in the section's flow
  (`flex-none`, never centred in the tab height), see `features/runs/detail/OutputsTab.tsx`.
- Error: read hooks throw and `QueryBoundary.tsx` catches, so a failed read never renders as an empty
  state. The ladder: a 404 renders `NotFound` (or the caller's `notFound`) and reports through
  `onNotFound`; any other API error renders its message with a retry that refetches the failed
  queries; a render crash falls to `ErrorBoundary.tsx`, a generic sentence plus collapsible details,
  never the raw exception as the headline. Boundaries nest and the nearest wins. Decorative reads
  (a tab's name, a status chip) opt out with `throwOnError: false` and fall back quietly; surfaces
  with partial failure (the map, a chart, the config tab) opt out too and render their own inline error.
- Dialogs: requested via `showDialog({ kind })` (`src/stores/dialogs.ts`), hosted once in
  `shell/AppDialogs.tsx`. Confirms go through `ConfirmDialog.tsx`.
- Overlays: dialogs, sheets, popovers and menus share one surface (`--pop-shadow`; 12px radius, dialogs 16px) and
  the `--scrim` backdrop, set by the `[data-slot]` block in `src/index.css`. Dialogs have 24px padding and
  no footer band. Width comes from `DialogContent size`: `sm` 384 (default, short forms and confirms),
  `md` 480, `lg` 640, `xl` 896 (fixed 80vh height), `full` 85vw (viewers), never a `max-w-*` class. A body that can outgrow the viewport
  goes in `DialogBody` (`components/DialogBody.tsx`), which scrolls and shows hairlines only on overflow.
  Tabs in a dialog sit under the header with one footer below them (`features/projects/dialogs.tsx`).
  Sheets float inset from the edge, header ruled off, actions pinned at the bottom
  (`features/runs/detail/JobSheet.tsx`).
- Dialog footer: Cancel, then the verb + noun primary, right-aligned; stacked primary-on-top on phones.
  Escape hatches and status ("GitHub issue instead", "3 selected") sit left via `md:mr-auto`.

## 4. Tables

- List pages: shadcn `Table` via `ListTable` (`list-controls.tsx`), straight on the global page card with
  no `Card` of its own. Text is `text-caption` (12.5px), headers 12px muted. Cells `px-2 py-1.25`; the
  primary cell is 500 weight at `py-2.25`. Primary column sticky left (`PINNED_CELL_CANVAS`). Header labels short,
  abstract ones get a `Tooltip`. Sortable headers show a muted `ArrowUpDown` icon until sorted. Rows use
  `TableRow variant="canvas"` for the hover fill.
- Rows: click target via `role="button"`, `tabIndex`, Enter/Space handler (`list-controls.tsx`). Last
  column is one `size-7` ghost icon `DropdownMenu` with `aria-label`; never multiple inline action buttons.
- Panel rows: 24px lists built on `Row` (`list-rows.tsx`) get their row menu from `Row`'s `menu` prop,
  which renders the `icon-xs` trigger. `reveal` puts it on the row-owned hover wrapper. A list renders
  no trigger of its own.
- Toolbar 8px above the table (`ListBody` in `list-page.tsx`): `FacetFilter`s on the left; right-aligned
  `SearchInput w-55 h-7` (220 by 28), ghost sm `Reset` when filtered, `ColumnsMenu`. Footer 10px below: `text-xs text-muted-foreground` count, and a
  `Pager` of two 24px ghost buttons around "N of M" (`ProjectsListPage.tsx`).
- States: loading keeps the header and search and fills the body with 6 `SkeletonRows` (9px header bars,
  10px bars in `py-2.75` cells, first column 150/190/120/170/140/180px, others 86px; `Skeleton` owns its
  `shape`). An empty list with no filter is the empty block alone, `py-17.5`, with an optional icon;
  `filteredEmpty` keeps the table with a clear-filters button (`ProjectsListPage.tsx`).
- Data grids (`components/list-controls.tsx` ListTable, `features/networks/tables/`): dense `p-2` cells, `tabular-nums`, key
  columns from the registry visible by default, sticky first column, column tooltips.
- Checkboxes only when bulk actions exist.

## 5. Forms and feedback

- Every input has a `FieldLabel`. Placeholder is an example value, never an instruction and never
  "e.g." (`placeholder="Search projects…"`, `placeholder="sk-…"`).
- Input by intent: up to four options `ToggleGroup` (`features/settings/panes.tsx` theme), more `Select`, long or
  searchable lists `Combobox` (`features/runs/detail/ConfigTab.tsx`). Booleans `Switch`.
- Over five fields: rest under a `Collapsible` "Advanced". Password inputs get a show/hide toggle
  in an `InputGroup` and live requirement feedback.
- Dialog forms are a `<form onSubmit>` so Enter submits, autofocus the first field, carry a Cancel
  button, disable submit until valid, show `Loader2` in the submit while pending (`features/projects/dialogs.tsx`).
  Labels above fields, one column; mark the uncommon case "(optional)" in the label, muted. A
  `FieldError` replaces the `FieldDescription` it contradicts rather than stacking under it.
- Validation: field-scoped errors inline via `FieldError` + `aria-invalid`, expanding the section that
  holds the field. Everything else through `showApiError` (`src/lib/api/queries/`).
- Three doors for a failure: a failed read goes to the nearest `QueryBoundary`, a failed write to
  `showApiError` as a toast, a field-scoped rejection inline in `FieldError`. A 403 reads the same
  inline and in a toast, since both show the server's message. Components outside `lib/api/` import
  `toast` from `@/lib/api/queries`, never from `sonner`.
- Success: `toast.success` from the mutation hook in `queries/` when nothing visible changes (create,
  delete, password change) or the change affects who can see or do what (visibility, role). In-place
  edits and toggles whose result is on screen (rename, assign, promote, settings saved) do not toast.
- Confirms: consequence in one sentence, confirm button verb + noun ("Delete project"), cancel names the
  safe path ("Keep project"), dialog stays open in a loading state until the mutation settles
  (`ConfirmDialog.tsx`). Cascading deletes state the blast radius as a `ConsequenceList` (counted rows,
  first names, "+N more").

## 6. Copy

- Sentence case everywhere. No ALL CAPS, no `uppercase tracking-wide` section labels; use
  `text-xs font-medium text-muted-foreground` (`features/library/LibraryRow.tsx`).
- CTAs are verb + noun with one concrete verb per action app-wide: Create (project, user, report, map,
  account), Import (network), Open (folder, project, run, report, chat), Start (chat), Delete, Save,
  Rename, Cancel run, Copy, Download, Edit, Stop, Send, Browse, Reload, Retry, Confirm, Sign in, Log out,
  Change password, Reset password, Approve, Reject, Enable, Disable, Unregister. The issue that adds
  a run-start CTA adds its verb here.
  Never "New X" (bar "New password", "New project" and the history popover's "New conversation", allowed in
  `.oxlintrc.json`), never "Add" as a creation verb ("Add to X" and "Add member" append and are allowed),
  never bare "OK", "Retry" not "Try again". The `cta-copy` lint rule (`lint/cta-copy.ts`) enforces "New X"
  and "OK".
- Enums and API values pass through `humanize()` (`src/lib/format.ts`) or the label maps in
  `components/run-status.tsx`, labels in `RUN_STATUS_LABEL` from `lib/run-status.ts`. Never render a raw enum.
- PyPSA identifiers (component class names, attribute names, statistic keys) are shown as PyPSA
  and the record serve them: neither renamed by hand nor sentence-cased. `humanize()` and the
  label maps stay the path for the app's own enums.
  PyPSA display names and descriptions (statistic names, attribute and component descriptions)
  come from the API, never from app-side label maps.
- Plain language at primary surfaces. One clause, no tool names (Snakemake, runner, env vars) in
  page subtitles or empty states.
- Numbers carry units (kV, MW, EUR) and `tabular-nums`. Dates through `components/date-time.tsx`.

## 7. Motion

- No entrance or stagger animation on page content, tables, or panels.
- Overlays keep the shadcn `tw-animate-css` defaults (`@import "tw-animate-css"` in `src/index.css`).
- Transitions only on color, opacity, transform, 120 to 200 ms (`transition-colors`,
  `transition-opacity` in `features/assistant/ChatMessage.tsx`). `animate-spin` for spinners, `animate-pulse` for skeletons.
- Exempt: the reply logo's thinking pulse (`features/assistant/ThinkingLogo.tsx`),
  replaced by the static logo and a muted `Thinking…` under `prefers-reduced-motion`.

## 8. Accessibility and responsive

- Every icon-only button has `aria-label` (`ProjectsListPage.tsx` row menu).
- Every clickable row is keyboard-activatable (`list-controls.tsx`, `list-rows.tsx`).
- Status is never color alone: distinct glyph + label, `aria-label` on dots (`components/run-status.tsx`).
- Focus indicator is `--ring` at full strength, 3:1 or better against every surface token in both schemes (the ring contrast test), never `/50`. The default is the global `:focus-visible` outline in the base stylesheet (2px solid, 2px outside); the stock `ui/` primitives keep their 3px halo and take the same colour from the unlayered `[data-slot]` rule there, `aria-invalid` excepted. `outline-none` or `outline-hidden` only where a ring width (`focus-visible:ring-2`) or an outline style (`focus-visible:outline-solid`; in Tailwind v4 `outline-2` alone stays suppressed) on the same element replaces it (lint rule `focus-pairing`, `lint/focus-pairing.ts`); a justified exception carries a disable comment with its reason. A row, tab or tile inside a clipped container insets the indicator (`-outline-offset-2` or `ring-inset`). A control whose fill equals `--ring` (the `default` button) offsets its ring by 2px in `--background` so it does not merge with the fill.
- Every text/background pair is a token pair that passes AA in both schemes (`src/tokens.css` header
  comment).
- Below `md`, secondary columns hide (`hidden md:table-cell`) and side panels close.
- `document.title` reflects the focused tab or page.

## 9. Forbidden

The lint rules `design/banned-classes`, `design/cta-copy`, `design/focus-pairing`, `shadcn/no-raw-colors`,
`shadcn/no-arbitrary-values` and `shadcn/no-restyle` (`.oxlintrc.json`, `lint/`) already reject raw palette
colors, arbitrary values, bare `z-N`, `shadow-md` and up, `font-bold`, `text-3xl` and up, `uppercase`,
`rounded-xl` and up (named radius tokens outside `ui/`), "New X" and bare "OK" copy, and restyled Button, Badge, Tabs and Toggle. What
they cannot see:

- Gradients, hero sections, heading-over-three-cards, marketing layouts. Exempt: `features/auth/*Page.tsx` keep the shadcn login split (brand panel
  `lg:block`, `text-2xl font-bold` h1, centered intro); the section bar's trailing fade
  (`[data-section-bar]::after` in `src/index.css`), masking its scrollable cut edge.
- Decorative icons, decorative badges, sparkline squiggles, emoji.
- `text-white`, `bg-white`, `bg-black`: the raw-colour rule lets them through, use a token.
- New fonts, mixed radii on one surface, nesting that breaks outer = inner + padding.
- Cards inside cards, bordered section wrappers, more than one primary button per view.
- Untouched shadcn defaults the app overrides: `Card` around a `Table` without `gap-0 py-0`; `Empty` in a
  table without `border-0 py-0`; section `TabsList` without `variant="line"`; `bg-transparent` on inputs
  (`src/index.css` fills them); row menu triggers that are not `size-7` in a table, or not `Row`'s
  `menu` in a panel list; raw `size-*` overrides on an icon button.
- Hand-rolled tables, menus, dialogs, toasts, tooltips, empty states, spinners.
- Multiple inline row actions, checkboxes without bulk actions, dropdowns for four or fewer options.
- Centered multi-line text (except the New project topic-tile titles, which may wrap to two lines), toasts for in-place edits, raw exception text as an error headline, raw enums.
- Entrance animations on content.
- A bare number in a filled Badge.

## 10. Reference screens

New screens must match one of these (routes in `src/App.tsx`):

- `/projects` list page: `features/projects/ProjectsListPage.tsx`
- run tab, inside a project workspace (`/projects/:projectId/*`, `workspace/kinds.ts`): `features/runs/RunPage.tsx`
- settings dialog: `features/settings/SettingsDialog.tsx`, opened only through `openSettings` (the rail's Settings button); `/settings` renders NotFound

The repo-root `e2e/screenshots/design.spec.ts` captures these screens, plus the shell, flyouts and On stage,
on the e2e test stack via `make screenshots`, at 1280 and 1920 wide, light and dark, into the gitignored
`frontend/screenshots/`. It commits nothing.
