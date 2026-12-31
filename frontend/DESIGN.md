# frontend/DESIGN.md

Rules for anyone touching `frontend/`. Paths are relative to `frontend/app/`. Each rule cites the file that
defines or exemplifies it. The reference is the shell canvas, rows "Picked: one sidebar card" and
"Picked: A - Drawer" (the phone): its values are the reference, not its code. Styling inside the cards (report, tables, run cards, forms) is not covered by it.

Three tiers, each built only from the one before:

1. Tokens: every colour, shadow, radius and type size, in `src/tokens.css` and `src/index.css`.
2. `ui/` variants: every look the shell needs is a named `cva` variant in `src/components/ui/`.
3. Screens compose variants and own layout only (spacing, flex, grid, width). They do not restyle surfaces.

## 1. Tokens

- Fonts: `--font-sans` system stack, `--font-mono` JetBrains Mono Variable (`src/tokens.css` `@theme inline`).
  No other font in chrome; chart text is IBM Plex Sans, set in `lib/chart-style/style.ts`.
- Type scale, app chrome, named `--text-*` tokens in `src/tokens.css`, never `text-[13px]`: 11 (`text-2xs`), 12
  (`text-xs`), 12.5 (`text-caption`, pill and table), 13 (`text-panel`, body), 13.5 (`text-thread`, assistant
  text, line-height 1.5), 14 (`text-section`, h2 at 600; `text-sm` stays the plain body size), 16
  (`text-dialog`, dialog heading), 20 (`text-title`, title), 28 / 600 (`text-hero`, line-height 36, the start
  screen heading in `features/assistant/NewChatComposer.tsx`). 24 / 700 (`text-2xl font-bold`) is the auth h1
  only. No `text-base`, `text-lg`, `text-xl` in chrome. A new token is also registered in `cn`
  (`src/lib/utils.ts`: `FONT_SIZE_TOKENS`, `SHADOW_TOKENS`), or tailwind-merge reads `text-<name>` as a
  colour and drops the wrong class.
- Type scale, report document only: named tokens in `src/tokens.css`, `--text-report-title` (32px),
  `--text-report-h1` (24px), `--text-report-h2` (20px), `--text-report-h3` (16px), `--text-report` (15px at
  1.6 line-height) and `--text-report-caption` (13px). They are registered in `FONT_SIZE_TOKENS` like the
  chrome tokens; `.report-doc .ProseMirror` in `src/index.css` reads them, the title takes `text-report-title`.
- Weights: `font-semibold` page titles, `font-medium` emphasis and headers, regular body. Hierarchy descends
  in weight and tone, never in size alone. `font-mono text-xs` for paths, ids, logs (`features/runs/detail/LogPanel.tsx`).
- Spacing: Tailwind 4px grid only. No arbitrary `[Npx]` sizes; `h-[22px]` is `h-6`, `[35px]` is `h-9`.
  Page content `gap-8` (`features/projects/ProjectsListPage.tsx`), sections `gap-8`, inside a
  block `gap-2` to `gap-4`, toolbars `px-3 py-1` (`workspace/Toolbar.tsx`).
- Radius: tokens in `src/tokens.css`: `--radius-control` 8px (button, input), `--radius-surface` 14px
  (the card, and every menu, panel and popover through `overlaySurface`), `--radius-dialog` 16px (dialogs, the palette, composer), `--radius` 10px (base of the `rounded-*` scale). The
  default Card is `rounded-2xl` (24px); `settings` cards take `--radius-surface`. Pill tabs are 9px. Badge and
  skeleton 6px, `kbd` 5px, chip 999px (plain values, not tokens). Only `ui/` uses the named tokens (`rounded-(--radius-*)`); the
  `radius-token` design-lint rule rejects them elsewhere. Nesting rule: outer = inner + padding.
- Shadows, tokens in `src/tokens.css`: `--pane-shadow` is the card's soft shadow and edge, shared by the card, the
  `command` search field and the segmented control (a 1px card line plus a faint drop). `--pop-shadow` is one shadow for popover, menu,
  dialog and palette, over `--scrim` (see §3 Overlays). Utilities `shadow-pane`, `shadow-pop`; the composer's
  `shadow-composer` adds a faint green glow (`src/index.css`).
- Z-index: one named scale outside `ui/`, utilities in `src/index.css`, merged by `cn()` (`z` group in
  `src/lib/utils.ts`); the lint message sends bare `z-N` here. Levels, lowest first:
  - none: DOM order. An element that only needs to paint above unlifted siblings gets no z utility (the
    loading spinner overlay in `features/networks/map/NetworkPreview.tsx`).
  - `z-raised`: lifted within its component: pinned body cells, controls above a stretched link, the map
    widget frame, timeline sticky headers.
  - `z-sticky`: sticky headers, the map control stack.
  - `z-pinned`: a pinned cell that must beat a sticky header (the table corner).
  - `z-overlay`: a cover over a group or region: edge-drop highlight, tab-strip drop indicator, report table
    of contents.
  - `z-50`: portalled `ui/` surfaces, the ceiling. It has no name and nothing outside `ui/` reaches it; stock
    `ui/` internals at z-10 and z-20 are accepted as shipped.

  A component using more than one named level puts `isolate` on its root, and the group body wrapper is isolated,
  so a level only competes with its siblings (`features/networks/tables/TablesView.tsx`,
  `workspace/stage/GroupBody.tsx`).

- Palette: semantic tokens only, no primitive layer (`:root` and `.dark` in `src/tokens.css`). Values follow the
  shell prototype; the shipped values in `src/tokens.css` win over any hex quoted here. See §2 Surfaces for the roles.
  Status colours are `success`, `info`, `warning`, `destructive`, muted; none is a UI accent.
- Run status maps onto Badge variants: QUEUED `secondary`, RUNNING `info`, COMPLETED `success`, FAILED
  and CRASHED `destructive`, CANCELLED `muted` (`components/run-status.tsx`).
- Dark mode: `.dark` class (`@custom-variant dark`, `src/lib/theme.ts`), the same three roles on dark values
  (shell prototype). Ground is the darkest step (`--ground`, about #121211) and the card one step
  lighter (`--card`, about #1b1b1a), never a light card. The card edge is its dark line. Saturated hues only
  through the lower-chroma dark tokens; `--primary` keeps its dark value. Ink and muted ink are pinned by the
  AA and ring-contrast tests in both schemes.
- Icons: lucide only (`components.json`), colored by `currentColor` or `text-muted-foreground`. Colored
  icons only for status through the status tokens. `size-4` in buttons, `size-3.5` in cells, `size-3` in
  xs controls.

## 2. Layout and hierarchy

### Surfaces

Three roles, nothing else. Dark mode maps the same roles (§1 Dark mode).

| Role   | Token                                | Light                 | Look                                                                                                 |
| ------ | ------------------------------------ | --------------------- | ---------------------------------------------------------------------------------------------------- |
| Ground | `--ground`, `bg-ground`              | warm grey, #f5f5f2    | Behind everything.                                                                                   |
| Card   | `--card`, `--pane-shadow`            | white                 | `--radius-surface` (14px), soft shadow, 1px line. Holds the rail and its view, chat, tabs and pages. |
| Ink    | `--foreground`, `--muted-foreground` | near-black, warm grey | Text on card and ground. Muted ink is darker than the prototype's grey so it passes AA.              |

Every panel is a card, at every width. The ground shows between cards, in the gap around them and around the phone's
bar, and nowhere else.

Supporting tokens: `--accent` and `--secondary` are the active-pill fill, `--muted` and `--surface-low` a faint
fill, `--border` and `--input` the hairlines, `--primary` the brand green (#0f7a55 in light), and `--info`,
`--warning`, `--success` and `--destructive` the muted status colours. `--accent` is not the ground: the two
tokens are independent. The exact values are in `src/tokens.css`; a change there is checked by the AA and
ring-contrast tests (`src/test/structure/ring-contrast.test.ts`).

The card is `ShellCard` (`components/ui/shell-card.tsx`): a rounded card with `--pane-shadow` and an optional header
row above its body. `surface="floating"` swaps in `--pop-shadow` for a chat opened over the content. There is no
second card surface. A card never holds another card.

### Shell

- Frame (`shell/AppShell.tsx`): from `md` up the rail beside the page or workspace, below `md` (the phone) the bar
  above it. The shell owns the one `--stage-gap` around and between them; pages and the workspace add no padding.
  Crossing `md` remounts neither the page, the chat nor the stage.
  - Rail (`shell/Rail.tsx`): a card of `Button variant="rail"` icons, 52px wide, each with a tooltip, no labels and no
    palette field. From the top: Start (the logo, linking to `/projects/new`, the landing, where `/` redirects; its
    tooltip shows the app and PyPSA versions, a line each at 75% of the tooltip's own text colour); in a project the
    switcher, a tile with the name's first grapheme (`Surface variant="mark"`), elsewhere Projects; Search and
    commands (⌘K); in a project the views. At the bottom: Settings and Account. The switcher's "All projects" row
    carries the Projects icon.
  - Views (`shell/views.ts`): Chats and Explorer, one rail button each under a short separator. A view lists, the chat
    talks, tabs show content: a click in a view opens or focuses a tab or switches the chat, and a view shows nothing
    of its own beyond its list. The open view shares the rail's one card, the sidebar card, past a hairline, 264px wide
    and not resizable. Its frame is `ViewPanel` (`components/view-panel.tsx`): a 42px header with the title, the view's
    actions and Close, over a scrolling list of `Item` `view` rows. A view opens from its rail button or the palette's
    "Open Chats" and "Open Explorer", and closes by Close or a second click on its button. One is open at a time,
    remembered per project and left out of the layout URL; a project opens with none until one was opened.
  - Chat and stage: the chat card sits left of the group cards. It can be hidden (⌘J or dragging it shut) and a grip on
    the workspace card's left edge reopens it; hidden, the resize handle lies in the gap beside the rail, so the rail
    and the first group stay one gap apart. In the chat card the thread text and the composer share one 14px side inset
    (`px-3.5`). There is no flyout and no layout mini-map.
  - Closing order: with a tab open, tab content keeps 480px (the focused group less an inspector beside it). A window
    too narrow for that closes the view, then the inspector, then the chat (`workspace/window-rule.ts`), stores
    nothing, and gives each back once it fits. A view the window closed stays wanted: its rail icon has a dashed
    outline and a tooltip that says it returns when the window is wider, and a click drops the wish. It never opens
    over the content. A closed chat does: a "Show chat" grip in the same place, or ⌘J, opens it floating, with a "Hide
    chat" grip on its right edge. The inspector does too, over the content's right edge.
  - Undo and redo (`workspace/stage/UndoRedo.tsx`): from `md` up, in the header of the last group, shown once the stage has
    layout history, the one that cannot act dimmed.
  - Command palette (`shell/CommandPalette.tsx`, ⌘K): a 640px dialog at every width (`CommandDialog`, `ui/command.tsx`),
    fixed 12vh from the top so the input stays put while results shrink, with a footer that names what Enter does.
  - Account menu (`shell/AccountMenu.tsx`): the avatar with the accessible name Account. It holds Settings, the balance
    line, feedback, Admin for admins, the theme and Sign out. Admin lives only here. When the balance line warns (below
    10% of the monthly credit, or zero), an 8px dot in its tone sits on the avatar's outer corner and the name and
    tooltip add the balance line, so the state is in words too. It is the one status dot besides `UnseenDot`, and only
    ever on the avatar. Its open state is neutral (`--foreground` 8%, as for every rail button), not a primary ring.
    In local mode there is no user: the trigger is a `CircleUser` icon, and the menu drops the user header and Sign out.
  - Workspace card, a group (`workspace/stage/Group.tsx`): a `ShellCard`; the stage is a flat row of 1 to 3 groups, with the transparent gaps between cards as the resize handles, `--stage-gap` (8px) wide, lit with a primary line on hover and drag (`workspace/stage/Stage.tsx`). The row holds at most as many 480px groups as fit with the view, inspector and chat closed (1 below about 1044px, 2 below about 1532px), and none drags narrower than 480px. A lower cap folds groups; the layout from before comes back, with no undo step, when the cap allows it, unless tabs or groups changed since. Its header row is the soft-pill tab strip (below) and three slots: the tab strip, then the "Add a tab to this group" plus and the more menu. Tabs that do not fit collapse into an "N more" pill that opens the tab list. A new group comes from dragging a tab to the workspace's left or right edge, the tab menu's "Move to new group" or ⌘\; at the cap, an edge drop is refused.
  - Side by side inside one tab exists only as the Compare tab (`features/compare/`): two surfaces at a fixed 50/50, under a slim header that names each half with its kind icon. Each half keeps its own section bar or toolbar, and the bars share the 32px height (`SectionBar` `h-8`, `Toolbar` `min-h-8` with `py-1`, so its 24px controls fill it exactly) so the rules meet the divider at one height.
  - Hovering or focusing a chart row in the chat marks its tab pill (or the overflow pill) with a neutral inset ring (`--ring`, `workspace/highlight.ts`), distinct from the active, pinned and placed-by-assistant marks and without changing the pill width.
  - A group is never empty: closing its last tab removes it. From `md` up a project with no tab open shows no stage at all: the chat card alone, until a tab opens (`workspace/chat-only.ts`), with thread and composer in a centred 640px column (`max-w-160`). Below `md` only a fresh project, with no networks, runs or reports, does that; any other shows the empty stage (`data-empty-stage`, home) under Tabs, a card with a header holding an active Home pill and the + button. A tab whose surface is gone shows the missing state ("This <noun> no longer exists", Close tab); a failed read shows the error state ("Could not load this <noun>", Retry, Details) (`workspace/stage/PaneState.tsx`). Both keep the layout.
  - The `wide:` breakpoint (`--breakpoint-wide`, 1600px) carries the 1920 values, such as the home column cap and the palette height; everything below it uses the 1280 values.
  - Pages render in `Outlet` and own their scroll (`h-full overflow-y-auto`). `body` never scrolls.
- Phone, below `md`: one place at a time, the chat or the focused tab, each one white card under the bar.
  - Bar (`shell/PhoneBar.tsx`): 44px, borderless on the ground. In a project: "Open sidebar", the title and a "Show"
    switch (`ToggleGroup variant="segmented"`) of Chat and Tabs, the latter with the number of open tabs. The title is
    the chat's name on the chat (`features/assistant/ChatTitle.tsx`, with its Rename and Delete menu) and the project's
    name on content. Tabs is disabled, not hidden, in a fresh project. Opening a tab brings Tabs forward.
  - Outside a project there is no drawer: the bar is the rail's entries in one row, tooltips and menus below.
  - Drawer (`shell/SidebarDrawer.tsx`): the sidebar card as a left sheet named "Sidebar", the whole rail beside one
    view. It opens on the view last open in the project, Chats when there is none, and a rail icon switches it. The
    palette's "Open Chats" and "Open Explorer" open it too. The view the desktop has open is left as it was. A pick (a
    chat or Explorer row, a project, a page), the palette, a dialog and a project change close it.
  - The chat card has no header row: the bar holds its title, and the Chats view holds history and new chat.
  - One group: the cap folds the tabs into it. The open tabs are the chips of its header, the active one with a "Close
    tab" button. There is no "Move to new group", no layout undo or redo, and no ⌘J or ⌘I.
  - Inspector: a header button, for a tab whose kind has sections, opens them as a bottom sheet named "Inspector" on
    `bg-inspector`, at most three quarters of the screen high, scrolling inside, with a Close button and no grab
    handle. It starts closed whatever the desktop remembers, and closes on a tab switch, on leaving Tabs and on an
    Outline jump.
- Card header row: a card's header row is 42px. The rail and the phone's chat card have none, and
  the chat card's from `md` up is its own (`features/assistant/AssistantHeader.tsx`). `ShellCardHeader` holds one of three things: tabs
  (a workspace card), a path (`ShellCardPath`, Admin › Users or Settings › General, the last segment in foreground) or a title
  (`ShellCardTitle`, Projects and the 404). Actions sit on its right. A page title lives in this row only; the
  body repeats none.
- Tabs, soft pill (`Tabs variant="pill"`): the active tab is a filled rounded pill on `--accent`, 30px high, `0 12px`,
  9px radius. No dividers between tabs, no folder shape, no top rule. Inactive tabs are muted text.
- Global page: `GlobalPage` (`components/global-page.tsx`), a `ShellCard` filling the stage on the ground, with the page's header row above a scrolling body. The body is centred with `18px 22px` padding, uncapped with 28px top (`full`, Projects) or capped at 1152px with 10px top (`admin`) or at 760px with 10px top (`settings`); `center` centres one block both ways (404, access denied). An optional `aside` column holds the Admin or Settings nav. Projects, Admin and Settings render this card; Admin shows no chat. `GlobalPageHeader` is the muted description and the right-aligned actions under the card header's title, as an h2. `ListShell` is that header over the list. A tab's `NotFound` renders without the card; the catch-all route and a missing project pass `framed`.
  Header row `flex flex-wrap items-end gap-4`: one-line
  `p.text-sm.text-muted-foreground` left, actions right (`ProjectsListPage.tsx`). Admin `max-w-6xl`.
- Start screen (`features/assistant/NewChatComposer.tsx`, `shell/StartRecents.tsx`), in the chat card, in a centred 640px column: the heading "What do you want to model?" (`text-hero`), the composer, then recent projects. Recent projects are a
  header row ("Recent projects", an "All projects" link to `/projects`) over up to 3 `Surface variant="row"` rows;
  nothing renders when there are none.
- Chat thread (`features/assistant/`), text at `--text-thread` (13.5px); chat text on the card with no size class of
  its own takes the card's 14px:
  - User message: right-aligned, at most about 86% of the column, with the surface radius (`Item variant="bubble"`), a flat `--muted` fill. Agent prose is unboxed.
  - Agent markdown (`Response.tsx`, the `ai-response` rules in `src/index.css`) has one scale: blocks are 8px apart (`space-y-2`); every heading level is the thread size and line height at weight 600, 16px above and 4px below, 0 above when first (the `h1` to `h6` elements stay for screen readers); lists have outside markers, 20px left padding and no item padding, nested the same; inline code is `--text-caption` (12.5px).
  - Code block: a rounded block (`--radius-md`) on `--muted`, clipped by the outer element, with a transparent 12.5px mono body and no header strip; the language label sits bottom right. Copy is a 24px target at full muted ink in the top right corner, shown on hover, on `:focus-visible` anywhere in the block and always on coarse pointers; on single-line blocks the label yields then. No download button.
  - Answer table (`AnswerTable.tsx`): hairline rows, no outer border and no filled header; the header is 12px, medium, muted and the cells `text-panel` (13px). The first column is flush left, the last flush right. Header and number cells stay on one line, text cells wrap at spaces with a minimum of `min-w-24`, and a wider table, or one taller than 384px (`max-h-96`, which cuts a row midway to show there is more), scrolls inside `ui/table`'s own container. Rows tint on hover with `TableRow variant="ground"`.
  - Block actions: a table carries a 28px chip above its top right corner (`Surface variant="actions"`) holding Copy table (tab-separated text) and, in a project, Add to report (the table's own markdown). The chip touches the table, outside its scroll box. It shows on hover of the block, on `:focus-visible` inside it, while its menu is open and always on coarse pointers, where the block gains `mt-8`; hidden, it takes no clicks but stays in the tab order.
- Composer: a subtle brand-green border and a faint green glow (`InputGroup variant="composer"`, `shadow-composer`),
  everywhere it appears; it is the one control whose focus stays green (a stronger green border, no ring). It is one of the only two places brand green is a surface colour.
- Colour rules: brand green marks the primary action and the composer, and nothing else. Focus rings and text
  selection are neutral (`--ring`, `::selection` in `src/index.css`). Status colours are muted, and state is
  never colour alone (§8).
- Tab pane: `flex h-full flex-col` > `SectionBar` (`workspace/SectionBar.tsx`, `h-8`, `text-panel`, scrolls sideways with a trailing fade, rendered only when a kind has more than one section) >
  the active section's `Toolbar` (`workspace/Toolbar.tsx`, left and right clusters, `px-3 py-1`, `min-h-8`) > body,
  assembled by `workspace/TabPage.tsx` from the kind's descriptor. A section has its own toolbar, body and
  the `section` URL field; anything that switches rendering inside a section is a toolbar control
  (`features/runs/detail/ConfigTab.tsx`), never a second bar; one item's detail is a sheet addressed in
  the URL (`features/runs/detail/JobSheet.tsx`); the tab strip names the entity, so no group repeats it.
- Inspector (`workspace/stage/`): a right column inside the focused group's card, beside the content from 784px of group width and over its right edge below that or when opened while the window closes it; toggled by ⌘I and the Inspector `IconButton` at the right end of the tab row (on a phone a sheet, above). It is hidden by default and its open state is remembered per tab. Its sections (labels in sentence case) come from the tab kind's `inspector` declaration, and a kind with none shows no button. A report has Outline, Properties, Linked and History; maps have a History section too. History shows the author, the origin chat and the versions with Restore. Anything not tied to one tab is a tab or a group, never a panel.
- Settings is a `GlobalPage` at `/settings/<section>` (`features/settings/SettingsPage.tsx`, panes in `panes.tsx`), its
  header row the path "Settings > section". The `aside` nav is a `Tabs variant="nav"` list grouped under the labels "You"
  and "This installation" (`features/settings/sections.ts`), each section with an icon, a column from `md` up and a
  scrolling row below. The labels are `aria-hidden` inside the one tablist, so arrow keys keep one order. The body holds
  the section's description over `Card variant="settings"` cards (`--card`, `--pane-shadow`, `--radius-surface`, rows
  ruled apart); a section that brings its own containers (`framing: "own"`: Shortcuts, Assistant model) is left
  unwrapped. These cards are the one exception to "No card inside a card". `/settings` opens the last section used,
  and picking a section replaces the history entry. Its Shortcuts section (`features/shortcuts/ShortcutsSection.tsx`) has one row per shortcut under
  the same four groups as the list dialog: a button that records the next key (Esc cancels), a Reset
  that appears only for an override, and Reset all. A reserved key is refused inline, a key another shortcut holds
  shows "Already used by <label>" with Replace and Cancel, and reset obeys the same check.
- Shortcuts: every shell key lives in one registry (`lib/shortcuts/registry.ts`) with an id, a default binding and
  the focus contexts it fires in (outside text fields, the composer, other text fields). One dispatcher
  (`lib/shortcuts/dispatch.tsx`) handles keydown and features register handlers with `useShortcut` where they mount.
  Bindings are rebindable per user (`localStorage`, keyed by user id). The set: ⌘K palette and search, Esc stop the agent,
  ⌘/ shortcut list, ⇧⌘O new chat, ⇧Esc or / focus the composer, ⌘\ new group (with a single tab in the focused group, the Explorer view), ⌥W close tab, ⌥⌘←/→ switch tabs
  (Ctrl+Alt off Mac), ⌘Z and ⇧⌘Z undo and redo outside text fields, ⌘J chat, ⌘I inspector. ⌘K, ⌘I and Esc also fire in
  the composer. Esc leaves an open dialog, menu or listbox alone. Rebinding refuses the browser-reserved list and Tab, alone or with Shift or Alt.
- Shortcut list: ⌘/ opens a dialog (`features/shortcuts/ShortcutListDialog.tsx`, requested with `showDialog({ kind: "shortcuts" })`)
  that lists every shortcut by group with its live binding, "Not set" when unbound, in dense ~32px rows so all groups fit at 800px high.
- Containers: white space groups, surfaces emphasize. A page is one `ShellCard`, a workspace the chat card beside one
  to three group cards; inside one a
  `Card` only around a table or a floating panel. No card inside a card, no bordered section wrappers.
- Metadata: one `·`-separated `text-xs text-muted-foreground` line (`features/runs/detail/RunMetaLine.tsx`); it never wraps, it truncates with an ellipsis and the full text is its title on hover.
- Metric blocks (reports, run overview): label `text-xs text-muted-foreground`, hero number
  `text-2xl font-semibold tabular-nums`, one context or delta line, one metadata line, left-aligned. No
  sparkline without an axis.
- Key/value: `dl.grid.grid-cols-[auto_1fr].gap-x-6.gap-y-1.5.text-sm`, `dt.text-muted-foreground`
  (`features/settings/panes.tsx`).
- Actions per view: one `default` Button, `outline` secondaries, `ghost` tertiaries, at most three visible
  in a header or an alert, the rest in a `DropdownMenu` overflow (`ProjectsListPage.tsx`).
- Progressive disclosure over density: advanced options behind `Collapsible`, details behind the
  row menu, never all at once.
- Text alignment: left. Centered only for single-line titles in `Empty` and auth cards, plus the start screen heading (`NewChatComposer.tsx`).

## 3. Components

- shadcn only, style `base-nova` on Base UI, neutral, lucide (`components.json`), from `src/components/ui/`.
  The inventory is the directory itself.
- Shared widgets live in `src/components/` (list controls and rows, skeletons, `ConfirmDialog.tsx`) and
  `src/workspace/` (`SectionBar.tsx`, `Toolbar.tsx`, `TabPage.tsx`). Look there before building one.
- A new `ui/` primitive only when no variant of an existing component fits (`Surface`, `Swatch`, `AuthPanel`). Otherwise add via the shadcn registry. Never edit `ui/` files
  beyond authoring variants (`*-variants.ts` plus the prop pass-through in the component); override
  structural primitives with `className` or `[data-slot]` rules in `src/index.css` (input-fill block at its end).
- Variants, one per look. Add a look as a
  variant here, never as classes on a screen:

  | Component   | Variant                                        | Look                                                                                                                                                                                                                            |
  | ----------- | ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
  | Card        | `settings`                                     | `--card`, `--pane-shadow`, `--radius-surface`, no gap or padding, direct children ruled apart by a top border (a Settings section's card) |
  | Item        | `panel`                                        | `min-h-8` (32px), `4px 10px`, gap 10, transparent border; its own `--accent` hover, and `--accent` when current (a row of a panel overlay); 44px high below `md` |
  | AuthPanel   | (one)                                          | `--muted` right half of the signed-out pages, hidden below `lg`; the large logo inset 96px, `object-contain`                                                                                                    |
  | AuthForm    | (one)                                          | Form column of the signed-out pages: 5px label gap, 10px input indent, page-coloured dark fills, `text-xs` hints and field errors |
  | Tabs        | `pill`                                         | 30px, `0 12px`, 9px radius, 13px. Inactive muted, active a filled pill on `--accent`, no dividers. `data-preview` is italic; `data-more` is the 11px "N more" pill, 18px high, radius 999, on `--accent`               |
  | Tabs        | `nav` (vertical)                               | 30px. Active filled with `--foreground` 10%, no border; the list is a `--ground` fill on the page's card                                                                                                                  |
  | Button      | `rail`                                         | 36x36, `--radius-control`, 18px icon. Idle muted. Hover, open and current are one neutral fill, foreground 8% (an entry of the rail); 44px below `md`                                                                                                                               |
  | Button      | `solid`                                        | `--foreground` fill, `--background` text, fades to 85% on hover. The composer's Stop, a filled square in a 28px pill                                                                                          |
  | Button      | `send`                                         | the `default` primary fill that stays at full strength while disabled, so an empty composer's Send does not dim                                                                                                  |
  | Button      | `link-destructive`                             | destructive text, underlined, no fill, for an action inside an error line                                                                                                                                |
  | InputGroup  | `composer`                                     | `--radius-dialog`, one row, `8px 8px 8px 14px`, `--card`, `shadow-composer`. Disabled: keeps `--card`, takes `--pane-shadow`; placeholder at opacity .7, the Send button area at .5 and Send at .45                           |
  | Item        | `bubble`                                       | Surface radius, `7px 12px`; in a card, a flat `--muted` fill with no shadow                                                                                                        |
  | Item        | `row`                                          | `6px 12px`, gap 9, `--accent` when current                                                                                                                                                                   |
  | Item        | `view`                                         | 28px, `0 8px`, gap 8, `--radius-control`, `--muted` on hover, `--accent` when current (a row of a rail view); 44px high below `md`                                                                                                 |
  | Skeleton    | `ground`                                       | `--foreground` at 9%, radius 6, the bars of a loading thread                                                                                                                                                        |
  | EmptyMedia  | `round`                                        | 36px, `rounded-full`, `--foreground` at 7%, muted-foreground `size-4` glyph; the icon of a column empty state                                                                                       |
  | ToggleGroup | `segmented`                                    | `--ground`, radius 10, padding 2. Active on `--background` with `--pane-shadow`                                                                                                                               |
  | ChoiceMark  | (component)                                    | 14px `aria-hidden` radio (round) or checkbox (rounded square) of an ask row. Checked: primary fill with a check. Unchecked: `--muted-foreground` border                                                    |
  | Toggle      | `chip` (`shape="pill"`)                        | radius 999, 12px, on state on `--accent`                                                                                                                                                       |
  | Badge       | `secondary` (default, neutral), `success`, `destructive`, `warning`, `outline` | radius 6px, 11px text                                                                                                                                                                                    |

  `Surface` also carries the map chrome: `float` (radius `lg` on the floating-control surface), `float-pill`
  (the same, `rounded-full p-1`) and `hit` (radius `md`, `--muted` on hover, a clickable row). `actions` is the chip that holds the icon buttons of an answer table: `--card`, `shadow-pane`, radius `lg`, 2px padding. `Swatch` has a
  `ramp` variant, a full-width gradient bar for a colour ramp. `Empty` has a `float` variant for the empty map, which takes its radius, border and fill from a `Surface` `float` around it, and a `framed` variant, a dashed outline for a placeholder among other content (`MissingFigure`).

  `Legend` (`components/map/Legend.tsx`) is the one map legend: swatch rows, bands, ramps and the ladder. The
  map tab's legend card, the layer sheet and the network layer all render it; none draws its own. Map-layer
  legends pass `compact`: rows packed `gap-0.5` with no padding, on the `Swatch` `layer` (10px, `rounded-sm`, no
  border) and `layer-ramp` (8px bar, `rounded-sm`, no border) variants.

  Report callout (`> [!NOTE]` and the other four kinds, `features/reports/doc/callout.ts`, styled in
  `src/index.css`): a 10% tint of the kind's status tone, no border, and a lucide icon with a label above the
  body. Tones: note `info`, tip `success`, warning `warning`, caution `destructive`. `important` is neutral, on
  `--secondary`. The label ink is the tone mixed 80% into `--foreground`, which holds AA on the tint in light
  and dark; the body stays `--foreground`.

  `Swatch` (`ui/swatch.tsx`) is the 7px, radius-2 legend square; the colour comes from `chartPalette`
 .

  `Kbd` `code` (`ui/kbd.tsx`) is a typed phrase: mono, radius 4, `--muted`, selectable. `Swatch`
  `carrier` is the 10px square with a hairline `foreground` 10% border, for carrier identity.

  Looks beyond the table sit on existing parts, one variant per look:
  - `Card` `outline`: radius 8, 1px border, no padding or gap. `embed`: the same on `--card` with `--border`
    (chat cards). `well`: radius 6 on `--muted` (a mono list).
  - `Badge` `chip`: border, `--card`, `--accent` on hover (monitor and run chips; link, button or span through
    `render`). `tag`: `--foreground` fill, `--background` text (capture labels).
  - `Button` `tile`: dashed border, `--muted` hover, radius 4 at `default` size (the add-tile). `knob`:
    `--popover` filled under its transparent border, 1px `--border` ring, `--muted` hover, used as `shape="pill"` over
    content (`icon-xs` removes a thumbnail, `icon-sm` scrolls the thread to the bottom).
  - `Card` `tile`: radius 6, 1px border on `--card` (the data card). `slot`: top radius 6 on `--muted` 40% (its figure
    slot). `code`: radius 6, 1px border on `--surface-low` (a log or shell command). `log`: top hairline on
    `--surface-low`, no radius (the log panel). `band`: top and bottom hairlines on `--muted` 20%, overflow hidden
    (the job peek). `footer`: a row under a top hairline on `--muted` 50%, bottom radius 8, `8px 10px`, 12px (the
    turn card's footer). `fault`: radius 6 on `--destructive` 5% (a job error message).
  - `Input` `command`: a search field with no border, `--background` in both themes and `--pane-shadow` (the library
    search, through `SearchInput`).
  - `Item` `option`: radius 4, `4px 6px`, gap 8, `--muted` on hover (a checkbox row in a popover).
  - `Table`: `TableHeader` `sticky` pins at the top on `--card` over `shadow-header-rule`; `TableRow` `ground` tints from `--foreground` (`bg-row-hover-ground`) for a table where the `--muted` mix is nearly invisible; `TableRow` `canvas` is a
    row on the page background, `--accent` while `aria-current`, with `PINNED_CELL_CANVAS` for its pinned column.
  - Hairlines are `Separator`; a library group header is an `Item` `row`.

  `Surface` (`ui/surface.tsx`, any element through `render`) holds the looks nothing else carries:
  `round` (radius 8), `edges` (top and bottom hairlines, transparent until `data-overflow`, the dialog body),
  `thumb` (radius 4, border, `object-cover`), `drop` (radius 4, 2px dashed border on `--popover`), `capture`
  (radius 4 with `shadow-capture-dim`, the screen-capture cut-out), `reference` (radius 4 on `--muted`, `--accent` on hover, the inline reference chip) and `row` (radius 6, `--accent` on hover, a recent-project row) and `mark` (radius `lg` on `--muted`, the rail's project letter).

  `Timeline` (`ui/timeline.tsx`) draws the run timeline: `TimelineLabel` (hover and pressed `--muted`),
  `TimelineBar` (status fill, outline when `cached`, ring when `selected`), `TimelineHeader` and `TimelinePeek`
  (on `--background`), `TimelineTrack` (left hairline) and `TimelineLine` (`tick` or dashed `failure`).

  `Rail` (`ui/rail.tsx`) draws the chat's work timeline, one row shape on a vertical line. `RailRow` is an icon, a
  short verb phrase (medium, foreground), its object (muted, one line) and an optional trailing value (a report's summary
  may wrap, and its icons then hold to the first line), and unfolds where it has something behind it, with a chevron on
  hover, focus and while open. `Rail` `solid` is the main line; `dashed` is a side branch, indented under the rows it
  left, headed by the branch's title and state (and "Stale" once the bundle changed after its review), its report the last row in foreground text. `RailStep` is a dot with
  the step's title and duration, `waiting` a hollow dot. Both lines are `--ring`, and the main one starts and ends
  on a dot where its first or last row is a step. A tool row's object is the first line of the call's first string
  argument that is not a bare UUID, cut only by the row's width. Status badges in the chat's work are `sm`.

  A reply has one timeline, where its first tool call happened (`features/assistant/WorkTimeline.tsx`), or after the
  text of a study reply without one. Open while the turn streams under "Working" with a spinner, folded once it settles
  to one line ("Worked 48s · 3 tools"), and a click toggles it. Show a duration or a count only where the data has one.

  A watch is one row under the call that armed it, on the newest reply that did: "Watching", the run's name, then
  "14 of 38 jobs" where the run has a total and the elapsed clock. It spins while live. Settled and not yet
  delivered, it takes its status badge or "Timed out" and a frozen clock. Live clocks turn over together
  (`lib/use-tick.ts`). The waiting step is a hollow dot with the
  next step's title and "waits for the run", on the last reply once it settles with a live run watch of its own.

  A reply has one turn card (`features/assistant/TurnCard.tsx`) after its text and timeline, listing what the turn
  made and changed. It is an `EmbedCard` of rows between hairlines, ordered charts, documents, tabs, runs, files, and a
  turn with no row has no card. A chart drawn inline in the answer stays there.

  A row is an `Item` `xs` at 12px: icon, kind (muted), name (semibold, one line), a run's status badge, what the turn
  did ("edited", "opened") and an up-right arrow. It is a link where its target can be opened, and has no arrow
  where it cannot, such as a run or document that is gone ("unavailable") or a chart document on no figure. A compare tab is named by its two halves.
  A document or figure the turn only linked carries no word for what happened. A placed figure and its chart document
  share the chart row.

  The files row is one `Item` `option` that toggles: "Files", "4 changed", the summed line counts and a chevron,
  folded by default. Unfolded it lists every path in mono, indented, with its counts.

  The footer is a `Card` `footer`: "Undo turn" (`outline` `xs`) beside one muted sentence on what it restores,
  deletes, closes and stops, then what it keeps. Only the last settled reply has it, for someone who may edit.

  Undone, each row shows its outcome ("kept", "removed", "restored", "closed", "stopped") in place of the arrow and
  what the turn did, every name turns muted, and the footer, on any turn, says what Undo stopped and kept.

  The running line (`features/assistant/RunningLine.tsx`) is one `EmbedCard` row docked between the thread and the
  composer, at the composer's width, shown only while a blocking branch or a watch is live. It shows the first one,
  branches before watches: spinner, name, status badge, progress, elapsed time (a branch has none) and "+N more".
  A click unfolds the timeline and centres its row, and a run without a row opens its tab.

  Button sizes: `default` 28px (`0 11px`, `--radius-control`), `sm` 24px (`0 8px`, 12px), `lg` 36px (auth and
  full-width buttons); icon sizes follow. Stat tile, skeleton, `Kbd`, `Empty` and `Table` take token changes
  only.

- Structure rule: surface styling (background, border, shadow, ring and radius classes) lives in `ui/`.
  `src/test/structure/surfaces.test.ts` fails on it in any other source file outside `lib/` and `test/`, unless the file is listed in
  `SURFACE_DEBT`. The list is debt: phase 2 (shell, workspace, stage) empties its entries, phases 3 (assistant)
  and 4 (global pages, shared non-`ui` components) are done, and an entry whose file is clean fails as stale.
  Map chrome is done: it composes `Surface` and `Legend`. The remaining map, chart and report entries wait on
  #1513. The two files with a radius debt, `Stage`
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
  explaining why), neutral focus ring (`--ring`), offset 2px on the `default` variant (`ui/button-variants.ts`). Dialog footer buttons `min-w-24`.
- Hide or disable: a control that cannot act until something happens elsewhere is hidden (not rendered, never
  `invisible`). A control that cannot act for a reason worth explaining is disabled and keeps its tooltip. The
  undo/redo pair is both: hidden with no history, and once shown the side that cannot act is dimmed (`workspace/stage/UndoRedo.tsx`).
- Reveal-on-hover lives on a row-owned wrapper around the button (`opacity-0 group-hover:opacity-100`),
  never on the button (`workspace/stage/Pill.tsx`).
- Tooltips on every icon-only button. A button with a shortcut shows it with `ShortcutKbd` (or `useShortcutLabel`) from
  the registry (`lib/shortcuts/registry.ts`), so a rebinding shows up in the tooltip and the palette at once.
- Loading: `PageSkeleton`, `TableSkeleton`, `DetailSkeleton` match the shape they replace
  (`components/skeletons.tsx`). A loading stand-in appears only at a boundary that knows the shape of what loads;
  the route level shows the plain ground (`shell/RouteFallback.tsx`), with a `Spinner` after 300 ms. `Spinner` renders after a
  150 ms delay by default (`ui/spinner.tsx` `delay` prop).
- Empty: a 36px round `EmptyMedia variant="icon"`, a 600 title and muted text; `Empty` + `EmptyHeader` + `EmptyTitle` + one `EmptyDescription` sentence of at most
  40 characters (one line at 375px at `text-sm`) + at most one CTA in `EmptyContent`, present only when an
  action from here ends the empty state; `border-0 py-0` inside a table (`ProjectsListPage.tsx`,
  `components/NotFound.tsx`); inside a tab, `border-0` and top-aligned in the section's flow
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
- Overlays: menus, panels and popovers share one surface, `overlaySurface` in `components/ui/overlay-variants.ts`
  (`--card`, `--pop-shadow`, `--radius-surface`); dialogs and sheets sit on `--pop-shadow` too, dialogs at 16px, over the
  `--scrim` backdrop. `DropdownMenuContent` and `PopoverContent` take `variant: "menu" | "panel"`,
  which sets padding, not a second recipe. Menu rows never wrap (`whitespace-nowrap`) and a menu grows with its rows from 176px (or its trigger's width) to 320px, where a user-supplied name truncates; a menu shortcut keeps at least 16px from its label;
  panel rows sit 4px in from the panel edge, as the palette's do. Dialogs have 24px padding and
  no footer band. The dark `--scrim` is 60% black (28% in light), so the dialog body reads against the backdrop. Width comes from `DialogContent size`: `sm` 384 (default, short forms and confirms),
  `md` 480, `lg` 640, `full` 85vw (viewers), never a `max-w-*` class. A body that can outgrow the viewport
  goes in `DialogBody` (`components/DialogBody.tsx`), which scrolls and shows hairlines only on overflow.
  Tabs in a dialog sit under the header with one footer below them (`features/projects/dialogs.tsx`).
  Sheets float inset from the edge, header ruled off, actions pinned at the bottom
  (`features/runs/detail/JobSheet.tsx`). `SheetContent variant="card"` is the phone's drawer and inspector sheet: inset by
  `--stage-gap`, `overlaySurface` with no padding or gap, a left one as wide as its content.
- Overlay rows (`overlayRowVariants`, `components/ui/overlay-variants.ts`) come in two tiers. The `menu` tier is a 28px
  row (`px-2`, gap 8) for a list of verbs: session, tab, group and row menus. The `panel` tier is a 32px row (`px-2.5`,
  gap 10) for a list of places: the account menu, the project switcher, the tab list, the chat history, the layer
  picker and the palette's results. Below `md` menu items and `Item variant="panel"` rows are at least 44px high; the
  layer picker's and the palette's rows stay 32px. A name that outgrows its row truncates. The fill is one `--accent` that follows `data-highlighted`, set for keyboard and pointer
  alike, with no separate hover class. The switcher, tab list and chat history rows are `Item variant="panel"`
  instead, not Base UI items, with the same measures and their own hover.
  Content rules: every action has a leading icon (muted in an `overlayRowVariants` row, foreground when highlighted), while checkbox and radio
  rows carry only their check at the right; a shortcut is read from the registry, never typed, as a `MenuShortcut` in a menu
  and a `ShortcutKbd` key cap in the palette; a destructive item is red (`variant="destructive"`) and goes last under a
  separator, and a menu whose only item is destructive has no separator.
- Dialog footer: Cancel, then the verb + noun primary, right-aligned; stacked primary-on-top on phones.
  Escape hatches and status ("GitHub issue instead", "3 selected") sit left via `md:mr-auto`.

Charts and maps: `chartStyle` (`lib/chart-style/style.ts`) is the one place for the look of a chart and a map
mark: palette, text, grid, reference lines (`marks.referenceLines`) and the map's `gridOpacity` and
`dimAlpha`. Compilers and mark builders name no style literal; `test/structure/chart-style.test.ts` fails
on one. No
ECharts theme is registered, the compilers still set options by hand.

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
- Report tables (GFM tables in a report) follow the `ui/table` language: full width, hairline rows with no
  vertical rules, a muted regular-weight `--text-report-caption` header, cells in the report body size.
- Numeric columns are right-aligned with `tabular-nums`, in report tables and in the network data tables
  alike. Network tables decide by dtype (`lib/dtype.ts`, `isNumericDtype`); report tables by cell text
  (`features/reports/doc/numeric-columns.ts`). Answer tables in chat share that rule through `lib/numeric-cells.ts`
  (`isNumericColumn`): a `remark` plugin right-aligns the columns it finds.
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
  Change password, Reset password, Approve, Reject, Enable, Disable, Unregister, Print (report, board). The issue that adds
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

- No entrance or stagger animation on page content, tables, panels, or charts.
- Overlays keep the shadcn `tw-animate-css` defaults (`@import "tw-animate-css"` in `src/index.css`).
- Transitions only on color, opacity, transform, 120 to 200 ms (`transition-colors`,
  `transition-opacity` in `features/assistant/ChatMessage.tsx`). `animate-spin` for spinners, `animate-pulse` for skeletons.
- Exempt: the reply logo's thinking pulse (`features/assistant/ThinkingLogo.tsx`),
  replaced by the static logo and a muted `Thinking…` under `prefers-reduced-motion`.
- Exempt: a data change inside content. A chart or map layer may tween for up to 700 ms, and the
  report caret replay may run for up to 2 s. Sankey, heatmap and polygon map charts snap instead:
  ECharts redraws their elements on every update. Grid map charts snap because only the cells' fill changes,
  and a custom series tweens no fill unless its cells ask for it. Lines past `MOTION.maxLinePoints` and other
  series past ECharts' own 2000 items snap too. First paint never animates, and under
  `prefers-reduced-motion` charts and the map snap and the report shows no caret. Every duration
  and easing comes from `MOTION` in `lib/chart-style/motion.ts`.

## 8. Accessibility and responsive

- Every icon-only button has `aria-label` (`ProjectsListPage.tsx` row menu).
- Every clickable row is keyboard-activatable (`list-controls.tsx`, `list-rows.tsx`).
- Status is never color alone: distinct glyph + label, `aria-label` on dots (`components/run-status.tsx`).
- Focus indicator is `--ring` at full strength, 3:1 or better against every surface token in both schemes (the ring contrast test), never `/50`. The default is the global `:focus-visible` outline in the base stylesheet (2px solid, 2px outside); the stock `ui/` primitives keep their 3px halo and take the same colour from the unlayered `[data-slot]` rule there, `aria-invalid` excepted. `outline-none` or `outline-hidden` only where a ring width (`focus-visible:ring-2`) or an outline style (`focus-visible:outline-solid`; in Tailwind v4 `outline-2` alone stays suppressed) on the same element replaces it (lint rule `focus-pairing`, `lint/focus-pairing.ts`); a justified exception carries a disable comment with its reason. A row, tab or tile inside a clipped container insets the indicator (`-outline-offset-2` or `ring-inset`). A control whose fill equals `--ring` (the `default` button) offsets its ring by 2px in `--background` so it does not merge with the fill.
- Every text/background pair is a token pair that passes AA in both schemes (`src/tokens.css` header
  comment).
- Responsive: the shell switches at `md` (`lib/hooks/use-mobile.ts`, §2 Shell), table columns hide at `md` and `lg`
  (`hidden md:table-cell`, `hidden lg:table-cell` in `ProjectsListPage.tsx`). Every page is usable at 390px.
- On a phone a list's primary cell takes the width left over and truncates, so the row menu stays on screen
  (`ListPage` `primary.className`, `max-md:w-full max-md:max-w-0`).
- Touch targets: rows and buttons in the drawer and the sheets are at least 44px below `md` (`max-md:min-h-11`,
  `max-md:size-11`), set in the shared component or variant. Desktop sizes do not change.
- The drawer and the sheets are named dialogs that trap focus and return it on close.
- `document.title` reflects the focused tab or page.

## 9. Forbidden

The lint rules `design/banned-classes`, `design/cta-copy`, `design/focus-pairing`, `shadcn/no-raw-colors`,
`shadcn/no-arbitrary-values` and `shadcn/no-restyle` (`.oxlintrc.json`, `lint/`) already reject raw palette
colors, arbitrary values, bare `z-N`, `shadow-md` and up, `font-bold`, `text-3xl` and up, `uppercase`,
`rounded-xl` and up (named radius tokens outside `ui/`), "New X" and bare "OK" copy, and restyled Button, Badge, Tabs and Toggle. What
they cannot see:

- Gradients, hero sections beyond the start screen, heading-over-three-cards, marketing layouts. Exempt: `features/auth/*Page.tsx` keep the shadcn login split (brand panel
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
- Centered multi-line text, toasts for in-place edits, raw exception text as an error headline, raw enums.
- Entrance animations on content.
- A bare number in a filled Badge.

## 10. Reference screens

The shell-level look, light and dark, is the shell canvas: row "Picked: one sidebar card" from `md` up, row
"Picked: A - Drawer" on a phone. The old design canvas is retired as a reference. New screens must match one of these
(routes in `src/App.tsx`):

- `/projects` list page, the full-width table: `features/projects/ProjectsListPage.tsx`
- run tab, inside a project workspace (`/projects/:projectId/*`, `workspace/kinds.ts`): `features/runs/RunPage.tsx`
- settings page: `features/settings/SettingsPage.tsx` at `/settings/<section>`

The repo-root `e2e/screenshots/design.spec.ts` captures these screens, plus the start screen, the workspace, the
account menu (opened from the rail's Account button), each Settings section at its route, the shortcut list dialog, Admin and its sections, on the e2e test stack via `make screenshots`, at 1280 and 1920 wide (the floating inspector and chat at 800), light and dark, into the gitignored
`frontend/screenshots/`. It commits nothing.
At 390x844, light and dark, it also captures the phone shots `phone-content`, `phone-inspector`, `phone-chat`,
`phone-drawer`, `phone-switcher`, `phone-start` and `phone-projects`.
