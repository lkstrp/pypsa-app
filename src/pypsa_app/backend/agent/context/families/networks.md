`list_networks` lists the project's networks as total, rows and note, at most 200 rows; pass the prefix argument, a path prefix such as `results/`, to narrow the listing and reach the rest. `describe_network` profiles one (solved, periods, horizon, step, bus carriers, storage, CO₂ bus and limit) and lists chart entries, each a definition or a skip reason: copy or edit a definition into `create_chart`. Open a network in a script as `pypsa.Network("<source_path>")`, with the source_path that `list_networks` or `describe_network` returns. Never pass it the record path: PyPSA opens that as an empty network, without an error. The code runs in the project directory, so the path resolves as written, not as a filesystem path of your own. If the file is only in the bucket, fetch it first.

A ready network without a source_path has no file PyPSA can open. Open its record instead, with the path `list_networks` returns, which is slower:

```python
from datarecord import Workspace
from datarecord.tools.pypsa import PyPSA

n = PyPSA.build(Workspace().at("<path>"))
```

A network listed as available is not converted yet. Call `describe_network` on it before you chart or cite it, which starts the conversion. While it is converting, call `describe_network` again after a moment. A script needs no conversion: it can open the source_path already.

Only `.nc` networks are read, `.h5` and `.xlsx` networks are not. Your sandbox
has no reader for them either, so give the user the line that converts one,
`pypsa.Network("x.xlsx").export_to_netcdf("x.nc")`, with the file's own name.

Names in a network are those of its file. A network in which two kinds of parts
share a name, for example a load and a generator, is listed as failed with the
reason until the names in the file differ. Buses, carriers and global
constraints may share a name with other parts.
