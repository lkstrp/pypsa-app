import { Fragment, type ReactNode } from "react"
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Columns3,
  Plus,
  Search,
  X,
} from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Pagination, PaginationContent, PaginationItem } from "@/components/ui/pagination"
import {
  PINNED_CELL_CANVAS,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { IconButton } from "@/components/icon-button"
import { Skeleton } from "@/components/ui/skeleton"
import { SkeletonRows } from "@/components/skeletons"
import { cn } from "@/lib/utils"

/**
 * The pieces every list surface needs: search, facet filters, column visibility,
 * sortable headers, paging. Callers own debounce, sort-cycle semantics and
 * density (via className) — these only own the markup.
 */

type Density = "xs" | "sm"

export interface FacetOption {
  value: string
  label: string
}

export interface ColumnOption {
  value: string
  label: ReactNode
  /** Renders a labelled separator whenever it changes between neighbours. */
  group?: string
}

/**
 * One entry per optional column, driving the header, the cells and the
 * empty-row colSpan alike. The primary column and the row menu are not here —
 * they always show, so ListTable takes them separately.
 */
export interface ListColumn<T> {
  value: string
  label: string
  /** Tooltip on the header, for labels a reader cannot decode from the word alone. */
  hint?: string
  /** Responsive visibility, applied to header and cells together. */
  className?: string
  cellClassName?: string
  /** A number or date: right-aligned in header and cells, with tabular figures. */
  numeric?: boolean
  /** API field, when the header sorts. */
  sortField?: string
  cell: (row: T) => ReactNode
}

export function SearchInput({
  value,
  onChange,
  placeholder,
  className,
  inputClassName,
  variant,
  type,
  autoFocus,
  "aria-label": ariaLabel,
}: {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  className?: string
  inputClassName?: string
  variant?: "default" | "command"
  type?: "text" | "search"
  autoFocus?: boolean
  "aria-label"?: string
}) {
  return (
    <div className={cn("relative", className)}>
      <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
      <Input
        type={type}
        variant={variant}
        className={cn("pl-8", inputClassName)}
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        autoFocus={autoFocus}
        aria-label={ariaLabel ?? placeholder}
      />
    </div>
  )
}

/**
 * One rounded "+ Title" chip per facet, so the options are one click away instead of buried
 * behind a generic filter label.
 */
export function FacetFilter({
  title,
  options,
  selected,
  onChange,
  className,
}: {
  title: string
  options: FacetOption[]
  selected: string[]
  onChange: (values: string[]) => void
  className?: string
}) {
  if (!options.length) return null

  const toggle = (value: string) =>
    onChange(selected.includes(value) ? selected.filter((v) => v !== value) : [...selected, value])

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={<Button variant="chip" size="xs" shape="pill" className={className} />}
      >
        <Plus />
        <span>{title}</span>
        {selected.length > 0 && (
          <span className="text-muted-foreground tabular-nums">{selected.length}</span>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {options.map((o) => (
          <DropdownMenuCheckboxItem
            key={o.value}
            checked={selected.includes(o.value)}
            onCheckedChange={() => toggle(o.value)}
            closeOnClick={false}
          >
            <span className="min-w-0 truncate">{o.label}</span>
          </DropdownMenuCheckboxItem>
        ))}
        {selected.length > 0 && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => onChange([])}>
              <X />
              Clear filter
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function ColumnsMenu({
  columns,
  hidden,
  onChange,
  size = "sm",
  className,
  label = "Columns",
  labelClassName,
}: {
  columns: ColumnOption[]
  hidden: string[]
  onChange: (hidden: string[]) => void
  size?: Density
  className?: string
  /** The trigger text, Attributes where the columns are PyPSA attributes. */
  label?: string
  labelClassName?: string
}) {
  if (!columns.length) return null

  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="outline" size={size} className={className} />}>
        <Columns3 />
        <span className={labelClassName}>{label}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {columns.map((c, i) => (
          <Fragment key={c.value}>
            {c.group && c.group !== columns[i - 1]?.group && (
              <>
                {i > 0 && <DropdownMenuSeparator />}
                {/* GroupLabel must sit inside a Group or Base UI throws (error #31). */}
                <DropdownMenuGroup>
                  <DropdownMenuLabel className="text-xs">{c.group}</DropdownMenuLabel>
                </DropdownMenuGroup>
              </>
            )}
            <DropdownMenuCheckboxItem
              checked={!hidden.includes(c.value)}
              onCheckedChange={(checked) =>
                onChange(checked ? hidden.filter((h) => h !== c.value) : [...hidden, c.value])
              }
              closeOnClick={false}
            >
              {c.label}
            </DropdownMenuCheckboxItem>
          </Fragment>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** Header cell button. The caller owns the cycle — two-state here, three-state in tables. */
export function SortButton({
  field,
  sortBy,
  sortDir,
  onSort,
  className,
  children,
}: {
  field: string
  sortBy: string
  sortDir: "asc" | "desc"
  onSort: (field: string) => void
  className?: string
  children: ReactNode
}) {
  return (
    <button
      className={cn("flex items-center gap-1 focus-visible:-outline-offset-2", className)}
      data-sort={sortBy !== field ? "none" : sortDir}
      onClick={() => onSort(field)}
    >
      {children}
      {sortBy !== field ? (
        <ArrowUpDown aria-hidden className="size-3 text-muted-foreground" />
      ) : sortDir === "asc" ? (
        <ArrowUp className="size-3" />
      ) : (
        <ArrowDown className="size-3" />
      )}
    </button>
  )
}

/** Wraps a header label in a tooltip when the word alone does not carry it. */
function HeaderHint({ hint, children }: { hint?: string; children: ReactNode }): ReactNode {
  if (!hint) return children
  return (
    <Tooltip>
      <TooltipTrigger render={<span className="underline decoration-dotted underline-offset-4" />}>
        {children}
      </TooltipTrigger>
      <TooltipContent>{hint}</TooltipContent>
    </Tooltip>
  )
}

/** A header cell while the list loads: a 9px bar in place of the label. */
function HeaderBar({ align = "start" }: { align?: "start" | "end" }) {
  return <Skeleton className={cn("h-2.25 w-14", align === "end" && "ml-auto")} />
}

/**
 * The table shell every list surface draws: sortable header, loading skeletons,
 * one empty state, then the rows. The caller owns what a row
 * means — its primary cell, its menu and what a click does.
 */
export function ListTable<T>({
  columns,
  rows,
  isLoading,
  primaryHeader,
  primaryHint,
  primarySortField,
  primaryClassName,
  sortBy,
  sortDir,
  onSort,
  rowKey,
  renderPrimaryCell,
  rowMenu,
  onRowClick,
  empty,
  filteredEmpty,
}: {
  columns: ListColumn<T>[]
  rows: T[] | undefined
  isLoading: boolean
  primaryHeader: string
  /** Tooltip on the primary header, same purpose as `ListColumn.hint`. */
  primaryHint?: string
  primaryClassName?: string
  rowKey: (row: T) => string
  renderPrimaryCell: (row: T) => ReactNode
  rowMenu?: (row: T) => ReactNode
  onRowClick?: (row: T) => void
  empty: ReactNode
  /** Shown instead of `empty` when filters are what emptied the list. */
  filteredEmpty?: ReactNode
} & (
  | {
      primarySortField: string
      sortBy: string
      sortDir: "asc" | "desc"
      onSort: (field: string) => void
    }
  | { primarySortField?: undefined; sortBy?: undefined; sortDir?: undefined; onSort?: undefined }
)) {
  // Primary column, the optional ones, and the row-menu column when there is one.
  const span = columns.length + (rowMenu ? 2 : 1)
  const sort = onSort && { by: sortBy, dir: sortDir, on: onSort }

  return (
    <Table>
      <TableHeader>
        <TableRow variant="canvas">
          <TableHead className={cn(PINNED_CELL_CANVAS, primaryClassName)}>
            <HeaderHint hint={primaryHint}>
              {isLoading ? (
                <HeaderBar />
              ) : sort && primarySortField ? (
                <SortButton
                  field={primarySortField}
                  sortBy={sort.by}
                  sortDir={sort.dir}
                  onSort={sort.on}
                >
                  {primaryHeader}
                </SortButton>
              ) : (
                primaryHeader
              )}
            </HeaderHint>
          </TableHead>
          {columns.map((col) => (
            <TableHead
              key={col.value}
              className={cn(col.className, col.numeric && "text-right tabular-nums")}
            >
              <HeaderHint hint={col.hint}>
                {isLoading ? (
                  <HeaderBar align={col.numeric ? "end" : "start"} />
                ) : sort && col.sortField ? (
                  <SortButton
                    field={col.sortField}
                    sortBy={sort.by}
                    sortDir={sort.dir}
                    onSort={sort.on}
                    className={col.numeric ? "ml-auto" : undefined}
                  >
                    {col.label}
                  </SortButton>
                ) : (
                  col.label
                )}
              </HeaderHint>
            </TableHead>
          ))}
          {rowMenu && <TableHead className="w-7" />}
        </TableRow>
      </TableHeader>
      <TableBody>
        {isLoading && <SkeletonRows rows={6} columns={columns.length + 1} />}
        {!isLoading && rows?.length === 0 && (
          <TableRow className="hover:bg-transparent">
            <TableCell colSpan={span} className="py-12">
              {filteredEmpty ?? empty}
            </TableCell>
          </TableRow>
        )}
        {rows?.map((row) => (
          <TableRow
            key={rowKey(row)}
            variant="canvas"
            className={cn("focus-visible:-outline-offset-2", onRowClick && "cursor-pointer")}
            tabIndex={onRowClick ? 0 : undefined}
            role={onRowClick ? "button" : undefined}
            onClick={onRowClick && (() => onRowClick(row))}
            onKeyDown={
              onRowClick &&
              ((e) => {
                if (e.target !== e.currentTarget) return
                if (e.key !== "Enter" && e.key !== " ") return
                e.preventDefault()
                onRowClick(row)
              })
            }
          >
            <TableCell className={cn("py-2.25 font-medium", PINNED_CELL_CANVAS, primaryClassName)}>
              {renderPrimaryCell(row)}
            </TableCell>
            {columns.map((col) => (
              <TableCell
                key={col.value}
                className={cn(
                  "text-caption",
                  col.className,
                  col.numeric && "text-right tabular-nums",
                  col.cellClassName,
                )}
              >
                {col.cell(row)}
              </TableCell>
            ))}
            {rowMenu && (
              <TableCell className="w-7 shrink-0" onClick={(e) => e.stopPropagation()}>
                {rowMenu(row)}
              </TableCell>
            )}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

export function Pager({
  offset,
  pageSize,
  total,
  onOffset,
  className,
}: {
  offset: number
  pageSize: number
  total: number
  onOffset: (offset: number) => void
  className?: string
}) {
  const page = Math.floor(offset / pageSize) + 1
  const pages = Math.max(1, Math.ceil(total / pageSize))

  // Native buttons keep the disabled affordance the Pagination links (anchors) cannot carry.
  return (
    <Pagination className={cn("mx-0 w-auto justify-start", className)}>
      <PaginationContent className="gap-0.5">
        <PaginationItem>
          <IconButton
            label="Previous page"
            variant="ghost"
            size="icon-xs"
            disabled={offset === 0}
            onClick={() => onOffset(Math.max(0, offset - pageSize))}
          >
            <ChevronLeft />
          </IconButton>
        </PaginationItem>
        <PaginationItem className="whitespace-nowrap px-1 text-xs tabular-nums text-muted-foreground">
          {page} of {pages}
        </PaginationItem>
        <PaginationItem>
          <IconButton
            label="Next page"
            variant="ghost"
            size="icon-xs"
            disabled={offset + pageSize >= total}
            onClick={() => onOffset(offset + pageSize)}
          >
            <ChevronRight />
          </IconButton>
        </PaginationItem>
      </PaginationContent>
    </Pagination>
  )
}
