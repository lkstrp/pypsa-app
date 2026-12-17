/**
 * The chart feature: `ChartView` posts a definition to the stateless render route and compiles the typed
 * payload into an ECharts option; `ChartPill` and `ChartFrame` wrap it for a report node or chat part.
 */
export { ChartView } from "./ChartView"

export { categoryAxisChrome, tooltipCard, valueAxisChrome } from "./compilers/theme"
export { ChartPill, CHART_PILL_HOVER_REVEAL_CLASSES } from "./ChartPill"
export { WIDTH_CLASSES, type WidthClass } from "./width"
export { ChartFrame } from "./ChartFrame"

export { CHART_ATTRS, chartDirective, definitionFromAttrs } from "./attrs"
export { useBoxSize } from "./slot-size"
export { AdjustPrompt } from "./AdjustPrompt"
