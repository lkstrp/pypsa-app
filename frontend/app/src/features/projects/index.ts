/**
 * The projects domain's public surface is the routed list page and the workdir tree.
 * The project dialogs and confirm stay off this barrel so the shell's lazy import() chunk keeps splitting.
 */

export { createdColumn } from "./columns"
export { ProjectNameCell } from "./ProjectNameCell"
