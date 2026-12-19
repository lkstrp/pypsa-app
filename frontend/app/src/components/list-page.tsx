import type { ComponentType, ReactNode } from "react"
import {
  keepPreviousData,
  useQuery,
  type QueryKey,
  type UseQueryOptions,
} from "@tanstack/react-query"
import { Loader2, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { GlobalPageHeader } from "@/components/global-page"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import {
  ColumnsMenu,
  FacetFilter,
  ListTable,
  Pager,
  SearchInput,
  type FacetOption,
  type ListColumn,
} from "@/components/list-controls"
import { useListState, useOffsetGuard, type ListState } from "@/components/use-list-state"

/**
 * The list surface every resource list shares: `ListShell` is the page chrome,
 * `ListPage` the whole list with URL state, query, toolbar, table and footer.
 */

export function ListShell({
  title,
  description,
  actions,
  children,
}: {
  /** Omitted where the card header already carries the page title. */
  title?: ReactNode
  description?: string
  actions?: ReactNode
  children: ReactNode
}) {
  return (
    <>
      <GlobalPageHeader title={title} description={description} actions={actions} />
      <div className="flex flex-col gap-8">{children}</div>
    </>
  )
}

/**
 * The pageSize every list surface pages at, pinned here since `ListBody`
 * owns the footer's `Pager` and no caller needs a different one.
 */
const PAGE_SIZE = 25

function ListBody<N extends string>({
  list,
  setList,
  filtered,
  clearFilters,
  total,
  noun,
  searchPlaceholder,
  facets,
  trailing,
  hideFooter,
  children,
}: {
  list: ListState<N>
  setList: (patch: Partial<ListState<N>>) => void
  filtered: boolean
  clearFilters: () => void
  total: number
  /** Singular noun for the footer count, e.g. "network"; pluralized with a trailing "s". */
  noun: string
  /** Omit for a list with no free-text field to search, hiding the search box entirely. */
  searchPlaceholder?: string
  facets?: ReactNode
  trailing?: ReactNode
  /** Drops the count and pager, for a list with nothing to count. */
  hideFooter?: boolean
  children: ReactNode
}) {
  return (
    <div className="flex flex-col">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        {facets && <div className="flex flex-wrap items-center gap-1.5">{facets}</div>}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {searchPlaceholder && (
            <SearchInput
              className="w-55"
              inputClassName="h-7"
              placeholder={searchPlaceholder}
              value={list.search}
              onChange={(v) => setList({ search: v, offset: 0 } as Partial<ListState<N>>)}
            />
          )}
          {filtered && (
            <Button variant="ghost" size="sm" onClick={clearFilters}>
              <X />
              Reset
            </Button>
          )}
          {trailing}
        </div>
      </div>

      {children}

      {!hideFooter && (
        <div className="mt-2.5 flex items-center justify-between text-xs text-muted-foreground">
          <span>
            {total} {noun}
            {total === 1 ? "" : "s"}
          </span>
          <Pager
            offset={list.offset}
            pageSize={PAGE_SIZE}
            total={total}
            onOffset={(o) => setList({ offset: o } as Partial<ListState<N>>)}
          />
        </div>
      )}
    </div>
  )
}

export type ListParams = {
  offset: number
  limit: number
  sort_by: string
  sort_dir: "asc" | "desc"
  filter_q?: string
}

export type ListResult<T> = { data: T[]; meta: { total: number } }

export type FacetDef<N extends string> = {
  name: N
  title: string
  options: FacetOption[]
}

/**
 * A resource list declared rather than wired. Read failures throw to the surrounding boundary.
 */
export function ListPage<T, R extends ListResult<T>, N extends string, K extends QueryKey>({
  storageKey,
  query,
  columns,
  sort,
  facets,
  noun,
  searchPlaceholder,
  primary,
  rowKey,
  rowMenu,
  onRowClick,
  empty,
  filteredEmpty,
  toolbar,
  toolbarWhenEmpty,
  hold = false,
}: {
  storageKey: string
  query: (params: ListParams) => UseQueryOptions<R, Error, R, K>
  columns: ListColumn<T>[]
  sort: { by: string; dir?: "asc" | "desc" }
  facets?: FacetDef<N>[]
  noun: string
  searchPlaceholder?: string
  primary: {
    header: string
    sortField: string
    hint?: string
    cell: (row: T) => ReactNode
  }
  rowKey: (row: T) => string
  rowMenu?: (row: T) => ReactNode
  onRowClick?: (row: T) => void
  empty: { icon?: ComponentType; title: string; description?: string; action?: ReactNode }
  filteredEmpty: string
  toolbar?: ReactNode
  /** An empty list keeps its search and facets above the block (admin sections), at 80px padding. */
  toolbarWhenEmpty?: boolean
  /** Keeps the list in its loading state while the page decides whether to show it at all. */
  hold?: boolean
}) {
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } =
    useListState<N, ListColumn<T>>(storageKey, columns, {
      sortBy: sort.by,
      sortDir: sort.dir,
      pageSize: PAGE_SIZE,
      facets: (facets ?? []).map((f) => f.name),
    })
  const result = useQuery({
    ...query(params),
    placeholderData: keepPreviousData,
  })
  const { data, isFetching } = result
  const isPending = hold || result.isPending

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isPending, setList as (patch: { offset: number }) => void)

  const isEmpty = !isPending && total === 0 && !filtered
  const Icon = empty.icon
  const emptyBlock = (
    <Empty className={cn("border-0", toolbarWhenEmpty ? "py-20" : "py-17.5")}>
      <EmptyHeader>
        {Icon && (
          <EmptyMedia variant="icon">
            <Icon />
          </EmptyMedia>
        )}
        <EmptyTitle>{empty.title}</EmptyTitle>
        {empty.description && <EmptyDescription>{empty.description}</EmptyDescription>}
      </EmptyHeader>
      {empty.action && <EmptyContent>{empty.action}</EmptyContent>}
    </Empty>
  )

  // A list with nothing in it and no filter to blame shows the empty block, not an empty table.
  if (isEmpty && !toolbarWhenEmpty) return emptyBlock

  return (
    <ListBody
      list={list}
      setList={setList}
      filtered={filtered}
      clearFilters={clearFilters}
      total={total}
      noun={noun}
      searchPlaceholder={searchPlaceholder}
      hideFooter={isEmpty || isPending}
      facets={facets?.map((f) => (
        <FacetFilter
          key={f.name}
          title={f.title}
          options={f.options}
          selected={list[f.name]}
          onChange={(v) => setList({ [f.name]: v, offset: 0 } as Partial<ListState<N>>)}
        />
      ))}
      trailing={
        <>
          {!isPending && isFetching && (
            <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
          )}
          {!isPending && !isEmpty && (
            <ColumnsMenu
              columns={columns}
              hidden={list.hiddenCols}
              onChange={(v) => setList({ hiddenCols: v } as Partial<ListState<N>>)}
            />
          )}
          {toolbar}
        </>
      }
    >
      {isEmpty ? (
        emptyBlock
      ) : (
        <ListTable
          columns={visibleColumns}
          rows={data?.data}
          isLoading={isPending}
          primaryHeader={primary.header}
          primaryHint={primary.hint}
          primarySortField={primary.sortField}
          sortBy={list.sortBy}
          sortDir={list.sortDir}
          onSort={toggleSort}
          rowKey={rowKey}
          renderPrimaryCell={primary.cell}
          rowMenu={rowMenu}
          onRowClick={onRowClick}
          empty={emptyBlock}
          filteredEmpty={
            filtered ? (
              <Empty className="border-0 py-0">
                <EmptyHeader>
                  <EmptyTitle>{filteredEmpty}</EmptyTitle>
                </EmptyHeader>
                <EmptyContent>
                  <Button variant="outline" size="sm" onClick={clearFilters}>
                    Clear filters
                  </Button>
                </EmptyContent>
              </Empty>
            ) : undefined
          }
        />
      )}
    </ListBody>
  )
}
