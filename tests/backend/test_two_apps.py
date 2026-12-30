"""Real `pypsa-app` processes on one data folder: one app, and the second start."""

import http.cookiejar
import json
import os
import re
import signal
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from pypsa_app.backend.local_instance import acquire, read_token, running_app
from pypsa_app.cli import SOURCE_ROOT, VERSION
from tests.support.git import mark_checkout
from tests.support.link_page import link_in
from tests.support.procs import LocalApps
from tests.support.waiting import wait_for

# One group, as the tests may all have to use one port.
pytestmark = pytest.mark.xdist_group("two-apps")

BOOT_SECONDS = 120.0


@pytest.fixture
def apps(tmp_path: Path):
    local = LocalApps(tmp_path)
    yield local
    local.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


def _get(url: str, *handlers, **headers) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), *handlers)
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read()


def _answering(apps: LocalApps, proc, url: str | None = None) -> None:
    def check():
        assert proc.poll() is None, apps.output(proc)
        try:
            _get(f"{url or apps.url}health")
        except OSError:
            return None
        return True

    wait_for(check, timeout=BOOT_SECONDS, message=lambda: apps.output(proc))


def _serving(apps: LocalApps, *args: str, cwd: Path | None = None):
    proc = apps.start("--no-browser", *args, cwd=cwd)
    _answering(apps, proc)
    return proc


def _checkout(path: Path) -> Path:
    path.mkdir()
    mark_checkout(path)
    return path


def _folder(path: Path) -> Path:
    path.mkdir()
    (path / "notes.txt").write_text("x")
    return path


def _project_of(output: str) -> str:
    return re.search(r"App: \S+/projects/([0-9a-f-]+)\?token=", output)[1]


def test_a_second_start_opens_its_folder_in_the_running_app(apps, tmp_path: Path):
    first = _serving(apps, cwd=_checkout(tmp_path / "first"))
    token = read_token(apps.data)

    second = apps.start(str(_folder(tmp_path / "second")), "--yes")

    assert apps.finished(second) == 0, apps.output(second)
    output = apps.output(second)
    project = _project_of(output)
    assert f"{apps.url}projects/{project}?token={token}" in output
    assert "Running upgrade" not in output
    assert "Worker started" not in output
    assert read_token(apps.data) == token
    assert first.poll() is None

    wait_for(
        lambda: True if apps.browser.exists() else None,
        timeout=30,
        message="no link was opened",
    )
    [page] = apps.browser.read_text().splitlines()
    opened = link_in(page)
    assert opened.startswith(f"{apps.url}projects/{project}?token=")
    assert token not in opened

    # The first app swaps the fresh code for its cookie and serves the project.
    jar = http.cookiejar.CookieJar()
    cookies = urllib.request.HTTPCookieProcessor(jar)
    assert _get(opened, cookies, _NoRedirect())[0] == 303
    assert [c.value for c in jar] == [token]
    status, body = _get(f"{apps.url}api/v1/projects/{project}", cookies)
    assert status == 200, body
    assert json.loads(body)["id"] == project

    manage = subprocess.run(
        [sys.executable, "-m", "pypsa_app.cli", "manage", "settings", "list"],
        env=apps.env(),
        capture_output=True,
        text=True,
        timeout=BOOT_SECONDS,
        check=False,
    )
    assert manage.returncode == 0, manage.stdout + manage.stderr

    first.send_signal(signal.SIGTERM)
    apps.finished(first)
    assert running_app(apps.data) is None
    assert read_token(apps.data) is None


@pytest.mark.parametrize(
    ("host", "name"), [("localhost", "localhost"), ("::1", "[::1]")]
)
def test_a_second_start_reaches_an_app_on_another_host(
    apps, tmp_path: Path, host, name
):
    url = f"http://{name}:{apps.port}/"
    first = apps.start(
        "--no-browser", "--host", host, cwd=_checkout(tmp_path / "first")
    )
    _answering(apps, first, url)

    second = apps.start(str(_checkout(tmp_path / "second")), "--no-browser")

    assert apps.finished(second) == 0, apps.output(second)
    assert f"App: {url}projects/" in apps.output(second)
    assert running_app(apps.data).url == url


def test_a_second_start_of_another_version_is_refused(apps, tmp_path: Path):
    first = _serving(apps, cwd=_checkout(tmp_path / "first"))
    facts = apps.data / "instance.json"
    facts.write_text(facts.read_text().replace(VERSION, "0.0.1"))

    second = apps.start(str(_checkout(tmp_path / "second")), "--no-browser")

    assert apps.finished(second) == 1, apps.output(second)
    assert "0.0.1" in apps.output(second)
    assert VERSION in apps.output(second)
    assert first.poll() is None


def test_a_start_after_a_kill_works_at_once(apps, tmp_path: Path):
    folder = _checkout(tmp_path / "study")
    first = _serving(apps, cwd=folder)
    token = read_token(apps.data)
    first.kill()
    apps.finished(first)
    # What the killed app left behind.
    assert running_app(apps.data) is not None

    again = _serving(apps, cwd=folder)

    wait_for(
        lambda: True if read_token(apps.data) not in {None, token} else None,
        timeout=30,
        message=lambda: apps.output(again),
    )
    assert "Database:" in apps.output(again)
    assert again.poll() is None


def test_the_lock_holds_across_a_reload(apps, tmp_path: Path):
    first = _serving(apps, "--reload", cwd=_checkout(tmp_path / "first"))
    token = read_token(apps.data)

    def servers():
        return re.findall(r"Started server process \[(\d+)\]", apps.output(first))

    wait_for(lambda: servers() or None, timeout=BOOT_SECONDS, message="no server")
    # A newer time on a watched file is enough, its content stays.
    os.utime(SOURCE_ROOT / "pypsa_app" / "__init__.py")
    wait_for(
        lambda: True if len(set(servers())) > 1 else None,
        timeout=BOOT_SECONDS,
        message=lambda: apps.output(first),
    )
    _answering(apps, first)

    assert acquire(apps.data) is None
    second = apps.start(str(_checkout(tmp_path / "second")), "--no-browser")
    assert apps.finished(second) == 0, apps.output(second)
    assert _project_of(apps.output(second))
    assert read_token(apps.data) == token

    first.send_signal(signal.SIGTERM)
    apps.finished(first)
    assert read_token(apps.data) is None


def test_two_first_starts_at_once_end_as_one_app(apps, tmp_path: Path):
    starts = [
        apps.start("--no-browser", cwd=_checkout(tmp_path / name))
        for name in ("one", "two")
    ]

    def handed_over():
        done = [proc for proc in starts if proc.poll() is not None]
        return done or None

    [second] = wait_for(
        handed_over,
        timeout=BOOT_SECONDS,
        message=lambda: "\n".join(apps.output(proc) for proc in starts),
    )
    [first] = [proc for proc in starts if proc is not second]

    assert second.returncode == 0, apps.output(second)
    assert first.poll() is None, apps.output(first)
    _answering(apps, first)
    token = read_token(apps.data)
    for proc in starts:
        assert f"?token={token}" in apps.output(proc)
    assert _project_of(apps.output(first)) != _project_of(apps.output(second))


def test_a_port_held_by_another_program_stops_the_start(apps, tmp_path: Path):
    other = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(apps.port), "--bind", "127.0.0.1"],
        cwd=_folder(tmp_path / "served"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for(
            lambda: _reached(apps.url),
            timeout=30,
            message="the other server never answered",
        )

        start = apps.start(cwd=_checkout(tmp_path / "study"))

        assert apps.finished(start) == 1, apps.output(start)
        assert "Address already in use" in apps.output(start)
        assert "token=" not in apps.output(start)
        assert not apps.browser.exists()
        assert not (apps.data / "instance.json").exists()
        assert read_token(apps.data) is None
    finally:
        other.kill()
        other.wait(timeout=30)


def _reached(url: str) -> bool | None:
    try:
        _get(url)
    except OSError:
        return None
    return True
