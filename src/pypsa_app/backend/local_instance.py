"""The lock, facts and secrets of a local app in its data folder.

Only the holder of the lock writes the token and the facts.
"""

import contextlib
import errno
import fcntl
import hashlib
import html
import json
import os
import re
import secrets
import stat
import tempfile
import time
from collections.abc import Generator
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

TOKEN_FILE = "token"  # noqa: S105 a file name
LOCK_FILE = "app.lock"
INSTANCE_FILE = "instance.json"
LINK_CODE_DIR = "link-codes"
LINK_CODE_SECONDS = 300

_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_LINK_CODE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_LINK_PAGE = """<!doctype html>
<meta charset="utf-8">
<meta http-equiv="refresh" content="0; url={link}">
<title>PyPSA App</title>
<a href="{link}">Open the app</a>
"""
_NO_FLOCK = frozenset({errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK, errno.ENOSYS})


@dataclass(frozen=True)
class RunningApp:
    """What a second start needs to know about the app that holds the lock."""

    version: str
    url: str


class InstanceLock:
    """The held lock of a data folder. A killed process gives it up by itself."""

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def acquire(data_dir: Path) -> InstanceLock | None:
    """Take the lock of the data folder, None if another process holds it."""
    _make_private(data_dir)
    # Never deleted, as two processes could then each lock a file of their own.
    fd = os.open(data_dir / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError as exc:
        os.close(fd)
        if exc.errno not in _NO_FLOCK:
            raise
        # Imported here, as the CLI loads this module for `--version` too.
        from pypsa_app.backend.errors import UnavailableError  # noqa: PLC0415

        msg = (
            "The data folder is on a file system without file locks. "
            "It must be on a local disk."
        )
        raise UnavailableError(msg) from exc
    return InstanceLock(fd)


def publish(data_dir: Path, app: RunningApp) -> None:
    """Tell later starts where the app of this data folder listens."""
    _replace_private(data_dir / INSTANCE_FILE, json.dumps(asdict(app)))


def running_app(data_dir: Path) -> RunningApp | None:
    """Return the published app, None without a whole file of this account."""
    content = _read_own(data_dir / INSTANCE_FILE)
    try:
        facts = json.loads(content) if content is not None else None
    except ValueError:
        return None
    if not isinstance(facts, dict):
        return None
    version, url = facts.get("version"), facts.get("url")
    if not isinstance(version, str) or not isinstance(url, str):
        return None
    return RunningApp(version=version, url=url)


def clear(data_dir: Path) -> None:
    """Remove the facts and the token of an app that no longer serves."""
    for name in (INSTANCE_FILE, TOKEN_FILE):
        (data_dir / name).unlink(missing_ok=True)


def write_token(data_dir: Path) -> str:
    """Begin a start: store a new token and void every earlier link."""
    _make_private(data_dir)
    with _link_codes(data_dir) as codes:
        for name in os.listdir(codes):  # noqa: PTH208 a descriptor
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=codes)
    token = secrets.token_urlsafe(32)
    _replace_private(data_dir / TOKEN_FILE, token)
    return token


def read_token(data_dir: Path) -> str | None:
    """Return the stored token, None without one this account wrote itself."""
    token = _read_own(data_dir / TOKEN_FILE)
    return token if token is not None and _TOKEN.fullmatch(token) else None


def mint_link_code(data_dir: Path) -> str:
    """Return a new code that opens the app once within `LINK_CODE_SECONDS`."""
    _make_private(data_dir)
    code = secrets.token_urlsafe(32)
    with _link_codes(data_dir) as codes:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        os.close(os.open(_code_name(code), flags, 0o600, dir_fd=codes))
    return code


def write_link_page(data_dir: Path, base: str, path: str) -> str:
    """Write a page that opens `path` of the app at `base`, and return its file URL.

    Only this account can read the page. Other accounts see the command line that
    opens a browser, which then names the page and not the link code.
    """
    link = open_url(base, path, mint_link_code(data_dir))
    name = f"{secrets.token_hex(16)}.html"
    with _link_codes(data_dir) as codes:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(name, flags, 0o600, dir_fd=codes), "w") as page:
            page.write(_LINK_PAGE.format(link=html.escape(link)))
    return (data_dir.resolve() / LINK_CODE_DIR / name).as_uri()


def redeem_link_code(data_dir: Path, code: str) -> bool:
    """Use up `code`, True if it was still good."""
    if not _LINK_CODE.fullmatch(code):
        return False
    name = _code_name(code)
    try:
        with _link_codes(data_dir) as codes:
            found = os.stat(name, dir_fd=codes, follow_symlinks=False)
            # Of two concurrent uses, only one delete succeeds.
            os.unlink(name, dir_fd=codes)
    except OSError:
        return False
    return _is_own_file(found) and time.time() - found.st_mtime <= LINK_CODE_SECONDS


def open_url(base: str, path: str, secret: str) -> str:
    """Return the link that opens `path` of the app at `base` with `secret`."""
    url, hash_, fragment = f"{base.rstrip('/')}/{path.lstrip('/')}".partition("#")
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}token={quote(secret, safe='')}{hash_}{fragment}"


def _replace_private(path: Path, content: str) -> None:
    """Swap in a new file of mode 0600 at once."""
    # Replacing swaps out a planted link instead of writing to its target.
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w") as file:
            file.write(content)
        Path(temp).replace(path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _read_own(path: Path) -> str | None:
    """Return the start of a regular file of this account, None for anything else."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            if not _is_own_file(os.fstat(file.fileno())):
                return None
            return file.read(4096).decode("ascii")
    except (OSError, UnicodeDecodeError):
        return None


def _make_private(data_dir: Path) -> None:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Refused for another account's folder, whose owner could swap the token.
    data_dir.chmod(0o700)


@contextlib.contextmanager
def _link_codes(data_dir: Path) -> Generator[int]:
    """Hold the link-code folder open, so no link can redirect what is done in it."""
    path = data_dir / LINK_CODE_DIR
    with contextlib.suppress(FileExistsError, FileNotFoundError):
        path.mkdir(mode=0o700)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o700)
        yield fd
    finally:
        os.close(fd)


def _code_name(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _is_own_file(found: os.stat_result) -> bool:
    return stat.S_ISREG(found.st_mode) and found.st_uid == os.geteuid()
