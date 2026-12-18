from _reports import Approval, Summary

from contextgraph import Autonomous, Spawn

node = Autonomous(
    id="summarise",
    report=Summary,
    spawn=(Spawn("confirm", blocking=True, report=Approval),),
)
