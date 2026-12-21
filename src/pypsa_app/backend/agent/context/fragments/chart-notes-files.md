This kind draws project files instead of networks: pass files
(project-relative paths) in place of networks. Call `describe_file` before
drawing a file, so the query uses names that exist; a file the hub does not
hold yet answers with its state and next step. A CSV names its coordinates lon
and lat, or wkt; a CSV table query sets no variable.

A window frames a map: a bbox [west, south, east, north], or a file with an
optional property filter {"file": ..., "property": ..., "values": [...]}, both
property and values or neither; the window file counts as a file of the chart.
A join colours the features of the first file from a second, table file: file,
on (the feature property), value (the table column) and key when the column
name differs; rows sharing a key combine by aggregate.

The grid source reads NetCDF or GeoTIFF, which arrives in lon/lat whatever its
CRS. band picks a band. classes groups integer codes into labelled classes
(codes, optional colour; a missing colour takes the shared palette). Window a
global raster: a full read is slow.

Set title, unit and credit in the query: the title says what the figure shows,
the unit replaces a missing or wrong one, and the credit carries the data
source's attribution, read from the file's attributes or from the user. The
sandbox draws nothing: compute any derived quantity into a file under the
project with the exec tools, then draw that file.
