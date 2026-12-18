"""Charts as definitions, rendered to typed payloads.

A definition is a source, form, query and networks. The client compiles and draws
the payloads.

A payload is typed data, never an ECharts option. `ChartDefinition`
validators read the values given, never `model_fields_set`. The committed
gallery (`make chart-gallery`) is the render proof.
"""
