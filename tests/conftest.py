"""Hooks, marker gating and env hygiene for the whole suite.

Import-light on purpose: `tests/runner`, `tests/recordstats` and
`tests/integration` collect through here without loading the app. The app world
lives in `tests/support/worlds.py`, the kvm world in `tests/support/vm.py`, and
the fixtures that touch app state import it inside their body, only once some
test module already did.
"""

# ruff: noqa: E402 the environment is set up between the imports

import os

from tests.support.data_folder import (
    _data_folder_untouched,  # noqa: F401
    _data_folder_untouched_at_end,  # noqa: F401
    install_guard,
    isolate,
)

# Before any import can build the settings, like the variable below.
isolate()
install_guard()

# No test fetches map tiles: set before any import can build the settings, so
# every Settings() the suite builds draws the chart maps without their
# OpenStreetMap context.
os.environ["PYPSA_APP_APP_OSM_TILES_URL"] = "none"
# The study tests walk the bundle stage, which the instance default switches off.
os.environ["PYPSA_APP_AGENT_STUDY_CONTROLS"] = "1"

import gc
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from limits.aio.storage import memory as limits_memory

from tests.support.fakes.fakellm import reset_gates
from tests.support.feedback_sink import stub_sink  # noqa: F401
from tests.support.guest_image import default_guest_image, is_path_like
from tests.support.library_caches import drop_closed_loops, drop_compiled_statements
from tests.support.shard import pytest_collection_modifyitems  # noqa: F401
from tests.support.vm import guest_image, microvm_runtime  # noqa: F401

_SETTINGS_MODULE = "pypsa_app.backend.settings"


def _app_loaded() -> bool:
    return _SETTINGS_MODULE in sys.modules


def _kvm_skip_reason() -> str | None:
    """Why a `kvm`-marked test can't run here, or None when it can."""
    from runner._vm.host import kvm_available

    if not kvm_available():
        return "KVM device /dev/kvm is missing or not accessible"
    image = default_guest_image()
    if is_path_like(image) and not Path(image).exists():
        return f"guest test image not found: {image}"
    return None


def pytest_configure(config: pytest.Config) -> None:
    """Start the session's real backends, or rebuild them from the controller's."""
    from tests.support import backends, shared

    workerinput = getattr(config, "workerinput", None)
    if workerinput is None:
        shared.start()
        backends.start()
    else:
        shared.install(workerinput[shared.WORKERINPUT_KEY])
        backends.install(
            backends.Backends.from_workerinput(workerinput[backends.workerinput_key()])
        )


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    """Hand the controller's backend set and shared folder to an xdist worker."""
    from tests.support import backends, shared

    node.workerinput[shared.WORKERINPUT_KEY] = str(shared.root())
    node.workerinput[backends.workerinput_key()] = backends.current().to_workerinput()


def pytest_unconfigure(config: pytest.Config) -> None:
    """Stop the containers the controller started and drop its shared folder."""
    if not hasattr(config, "workerinput"):
        from tests.support import backends, shared

        backends.stop()
        shared.stop()


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """Name the real backends this session skipped, once, on the controller."""
    from tests.support import backends

    line = backends.summary_line(backends.current())
    if line is not None:
        terminalreporter.write_line(line)


def pytest_collection_finish() -> None:
    """Take what imports and collection built out of every later garbage collection.

    It lives until the session ends, and walking it again and again took a tenth
    of the CPU.
    """
    gc.collect()
    gc.freeze()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Give `db_engine` its legs after `pytest_configure` has started the backends."""
    if "db_engine" in metafunc.fixturenames:
        from tests.support.backends import engine_params

        metafunc.parametrize("db_engine", engine_params(), indirect=True)


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Gate `kvm`-marked tests on what they need to run.

    Skips without /dev/kvm and a guest image, unless REQUIRE_KVM_TESTS=1, which
    makes a missing prerequisite fail.
    """
    if item.get_closest_marker("kvm") is not None:
        _skip_or_fail(_kvm_skip_reason(), "REQUIRE_KVM_TESTS")


def _skip_or_fail(reason: str | None, require_env: str) -> None:
    if reason is None:
        return
    if os.environ.get(require_env) == "1":
        pytest.fail(reason)
    pytest.skip(reason)


# The settings `_install_test_settings` built last, with what they were built from.
_test_settings: tuple[Any, dict[str, str], Any] | None = None


def _install_test_settings(settings_module: Any) -> None:
    """Install the settings a test starts on, rebuilt only when their base changed.

    A build reads every bundled model manifest. The model is frozen, so the tests
    of a worker can share one.
    """
    global _test_settings
    base = settings_module.current()
    env = {k: v for k, v in os.environ.items() if k.startswith("PYPSA_APP_")}
    if (
        _test_settings is None
        or _test_settings[0] is not base
        or _test_settings[1] != env
    ):
        built = settings_module.install_overrides(app={"knowledge_dir": None})
        _test_settings = (base, env, built)
    settings_module.install(_test_settings[2])


@pytest.fixture(autouse=True)
def _process_state() -> Iterator[None]:
    """Isolate every test from process state, such as settings and singletons.

    Also drops a developer's `PYPSA_APP_APP_KNOWLEDGE_DIR`: unit tests read the
    bundled tree unless passed `app.knowledge_dir`. Takes no fixtures and must be
    set up before `monkeypatch`. A no-op until a test module imported the app.
    """
    if not _app_loaded():
        yield
        return
    import pypsa_app.backend.settings as settings_module
    from pypsa_app.backend import process_state
    from pypsa_app.backend.jobs import nudge
    from pypsa_app.backend.jobs.nudge import MemoryJobNudge
    from recordstats import set_record_link_roots, set_record_pin_dir

    instance = settings_module.current()
    _install_test_settings(settings_module)
    yield
    settings_module.install(instance)
    process_state.reset()
    nudge.install(MemoryJobNudge())
    set_record_link_roots()
    set_record_pin_dir(None)


@pytest.fixture(autouse=True)
def _library_caches() -> Iterator[None]:
    """Release each test's engine and event loops, which library caches keep alive."""
    yield
    drop_closed_loops()
    if _app_loaded():
        drop_compiled_statements()


@pytest.fixture(autouse=True)
def _frozen_ratelimit_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the clock `limits`' MemoryStorage counts windows by mid-minute,
    mid-hour and mid-day, so a test's burst of requests never straddles a
    window boundary, where the sliding counter's weighting of the previous
    window lets the N+1th request through."""
    monkeypatch.setattr(
        limits_memory, "time", SimpleNamespace(time=lambda: 1_800_000_030.0)
    )


@pytest.fixture(autouse=True)
def _no_otel_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer shell with an OTLP endpoint set must not turn assistant
    trace export on inside the suite. The tracing tests inject their own
    exporter through ``telemetry.configure(exporter=...)`` instead."""
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)


@pytest.fixture(autouse=True)
def _fakellm_gates() -> Iterator[None]:
    """Free any fake-LLM reply a test left held on a gate, and forget its name."""
    yield
    reset_gates()


@pytest.fixture(autouse=True)
def _vm_store_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """`VmSettings` requires a store dir, and every exec host app builds one."""
    monkeypatch.setenv("VM_STORE_DIR", "/data/store")


@pytest.fixture(autouse=True, scope="session")
def _no_developer_dotenv() -> Iterator[None]:
    """Settings() built inside tests must not read a developer's named env file."""
    with pytest.MonkeyPatch.context() as patcher:
        patcher.delenv("PYPSA_APP_ENV_FILE", raising=False)
        yield


@pytest.fixture(autouse=True)
def _keep_caplog_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep caplog working: `create_app` reconfigures logging with `force=True`."""
    if not _app_loaded():
        return
    monkeypatch.setattr(
        "pypsa_app.backend.observability.bootstrap.configure_logging", lambda *_: None
    )


@pytest.fixture
def at_checkpoint() -> Iterator[Any]:
    """Arm `at_checkpoint(name, fn)`, fires once, fails the test if never hit."""
    from tests.support.checkpoints import checkpoints

    with checkpoints() as arm:
        yield arm
