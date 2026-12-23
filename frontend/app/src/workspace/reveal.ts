import { tabKey, type FieldPatch } from "./codec"
import { markUnseen } from "./attention"
import type { Address } from "@/lib/api/types"
import { fromWireSurface } from "./assistant-layout/wire"
import { requestFocus } from "./focus"
import { fieldOf, kindOf, type TabDescriptor } from "./kinds"
import { descOf, refOf, useLayoutStore } from "./layout/store"

interface AddressedTab {
  desc: TabDescriptor
  /** The fields that put the tab at the address, only those the kind declares. */
  fields: FieldPatch
  section?: string
  item?: string
}

/**
 * The tab an address names, null when its surface does not decode. A section the kind does not
 * declare is dropped with its item. An item without a section goes to the kind's default section.
 */
export function addressTab(address: Address, projectId: string): AddressedTab | null {
  const at = address.surface.indexOf(":")
  if (at < 0) return null
  const ref = fromWireSurface(
    { kind: address.surface.slice(0, at), id: address.surface.slice(at + 1) },
    projectId,
  )
  const desc = ref && descOf(ref, projectId)
  if (!desc) return null
  const kind = kindOf(desc)
  const declared = (id: string) => kind.sections.some((s) => s.id === id)
  const wanted = address.section || undefined
  const section =
    wanted !== undefined
      ? declared(wanted)
        ? wanted
        : undefined
      : address.item
        ? kind.defaultSection(undefined)
        : undefined
  const item = section !== undefined && address.item ? address.item : undefined
  const fields: FieldPatch = {}
  if (section !== undefined && fieldOf(kind, "section")) fields.section = section
  if (item !== undefined && fieldOf(kind, "item")) fields.item = item
  return { desc, fields, section, item }
}

/**
 * Show an address on the stage of the active project, false when the project is another or the
 * surface does not decode. By default it opens or activates the tab at the section and item and
 * rings the item. `placed` is for a tab already on the stage: it sets the fields and rings.
 * `background` opens the tab behind the shown one at its section only, leaves an open tab alone,
 * flags the section unseen and rings nothing.
 */
export function reveal(
  address: Address,
  projectId: string,
  opts?: { background?: boolean; placed?: boolean },
): boolean {
  const store = useLayoutStore.getState()
  if (store.activeProjectId !== projectId) return false
  const tab = addressTab(address, projectId)
  if (!tab) return false
  const { desc, fields, section, item } = tab
  if (opts?.background) {
    const { item: _item, ...sectionOnly } = fields
    store.open(desc, { background: true, fields: sectionOnly })
    if (section !== undefined) markUnseen(tabKey(desc), section)
    return true
  }
  if (opts?.placed) store.setFields(refOf(desc), fields)
  else store.open(desc, { fields })
  if (section !== undefined && item !== undefined) requestFocus(tabKey(desc), section, item)
  return true
}
