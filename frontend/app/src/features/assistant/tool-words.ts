import {
  BookOpen,
  ChartColumn,
  CircleStop,
  Download,
  Eye,
  FileCode2,
  FileInput,
  FilePen,
  FilePlus2,
  FileText,
  Flag,
  FlaskConical,
  LayoutDashboard,
  List,
  ListChecks,
  type LucideIcon,
  MessageSquarePlus,
  MonitorPlay,
  Play,
  Search,
  Send,
  Server,
  SlidersHorizontal,
  Table,
  Terminal,
  Trash2,
  Undo2,
  Wrench,
  Zap,
} from "lucide-react"
import { PypsaIcon } from "@/components/PypsaIcon"

interface ToolWords {
  verb: string
  icon: LucideIcon
}

const words = (verb: string, icon: LucideIcon): ToolWords => ({ verb, icon })

/**
 * Each tool of `backend/agent/*_tools.py` in plain words. `test_tool_words.py` keeps the
 * table equal to the tool families. Tools that hand over to a study step or start a
 * branch are not in it: they show their title.
 */
const TOOL_WORDS: Record<string, ToolWords> = {
  add_backend: words("Added a backend", Server),
  adjust_chart: words("Changed a chart", ChartColumn),
  attach_run: words("Attached a run", FileInput),
  cancel_run: words("Cancelled a run", CircleStop),
  chart_reference: words("Looked up", BookOpen),
  check_study: words("Checked the study", ListChecks),
  close_study: words("Closed the study", Flag),
  copy_analysis_code: words("Copied analysis code", FileCode2),
  create_chart: words("Created a chart", ChartColumn),
  create_report: words("Created", FilePlus2),
  create_table: words("Created a table", Table),
  describe_file: words("Described", FileText),
  describe_network: words("Described", PypsaIcon),
  draft_feedback: words("Drafted feedback", MessageSquarePlus),
  drop_spec: words("Dropped", Trash2),
  dry_run: words("Dry run", FlaskConical),
  edit_file: words("Edited", FilePen),
  edit_report: words("Edited", FilePen),
  fetch_files: words("Fetched files", Download),
  find_runs: words("Searched runs", Search),
  get_carrier: words("Looked up", BookOpen),
  get_data_quality: words("Looked up", BookOpen),
  get_input_figures: words("Looked up", BookOpen),
  get_method: words("Looked up", BookOpen),
  get_policy_coverage: words("Looked up", BookOpen),
  get_quantity: words("Looked up", BookOpen),
  get_run_status: words("Looked up a run", BookOpen),
  get_topic_approach: words("Looked up", BookOpen),
  get_topic_card: words("Looked up", BookOpen),
  list_carriers: words("Listed carriers", List),
  list_documents: words("Listed documents", List),
  list_models: words("Listed models", List),
  list_networks: words("Listed networks", PypsaIcon),
  list_topics: words("Listed topics", List),
  monitor: words("Watched", Eye),
  place_charts: words("Placed charts", LayoutDashboard),
  query_policy: words("Queried policy", Search),
  read_bundle: words("Read the bundle", FileText),
  read_chart: words("Read a chart", ChartColumn),
  read_document: words("Read", FileText),
  read_file: words("Read", FileText),
  revert_workflow_edits: words("Settled leftover edits", Undo2),
  run_config: words("Started a run", Play),
  run_python: words("Ran", FileCode2),
  run_shell: words("Ran", Terminal),
  save_document: words("Wrote", FilePen),
  settle_spec: words("Settled", SlidersHorizontal),
  show_on_stage: words("Showed", MonitorPlay),
  submit_bundle: words("Submitted", Send),
  write_bundle: words("Wrote the bundle", FilePen),
  write_file: words("Wrote", FilePen),
}

/** Unknown and MCP tools keep their raw name. */
export function toolWords(name: string): ToolWords {
  if (Object.hasOwn(TOOL_WORDS, name)) return TOOL_WORDS[name]
  return words(name, name.startsWith("mcp__") ? Zap : Wrench)
}
