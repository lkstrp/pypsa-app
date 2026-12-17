"""The microVM substrate, the one package importing `microsandbox`.

Consumers drive `Vm` handles and never name `Sandbox`. One `VmHost` per exec
host hands out `Vm` handles sized by `VmSpec`, all counted by one `VmCap`. Only
`runner.exechost._app` and `runner.exechost._settings` import this package.
"""

from runner._vm.executor import MicroVMRuntime
from runner._vm.handle import Vm
from runner._vm.host import KIND_CALL, KIND_RUN, VmCap, VmHost
from runner._vm.settings import VmSettings
from runner._vm.spec import VmSpec
from runner._vm.transport import MicroVMTransport

__all__ = [
    "KIND_CALL",
    "KIND_RUN",
    "MicroVMRuntime",
    "MicroVMTransport",
    "Vm",
    "VmCap",
    "VmHost",
    "VmSettings",
    "VmSpec",
]
