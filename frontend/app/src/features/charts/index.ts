/**
 * The chart feature: `ChartView` posts a definition to the stateless render route and compiles the typed
 * payload into an ECharts option; `ChartPill` and `ChartFrame` wrap it for a report node or chat part.
 */
export { ChartView, FileState, RenderError } from "./ChartView"
export { ChartGate } from "./ChartGate"
export { PrintButton } from "./PrintButton"

export { categoryAxisChrome, tooltipCard } from "./compilers/theme"
export { ChartPill, CHART_PILL_HOVER_REVEAL_CLASSES, CHART_PILL_ROOT_CLASSES } from "./ChartPill"
export { WIDTH_CLASSES, type WidthClass } from "./width"
export { ChartFrame } from "./ChartFrame"
export { MissingFigure } from "./MissingFigure"
export { downloadCsv, downloadEChartPng } from "./export"

export { CHART_ATTRS, citeDirective, definitionFromAttrs, directiveProblem } from "./attrs"
export { useBoxSize } from "./slot-size"
export { AdjustPrompt } from "./AdjustPrompt"
export { isOlderPin, type AdjustTarget } from "./adjust"
