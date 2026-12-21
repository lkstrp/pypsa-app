from _reports import Fetched

from contextgraph import Autonomous, Fields, Handle, Spawn


class ProbeIn(Fields):
    earlier: Handle[Fetched] | None = None
    watch: tuple[Handle[Fetched], ...] = ()


node = Autonomous(
    id="probe",
    accepts=ProbeIn,
    report=Fetched,
    spawn=(Spawn("fetch", blocking=False, report=Fetched),),
)
