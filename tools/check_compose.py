"""Check a rendered compose model: the service set, exec-host isolation and runtime.

The exec host is the only service with KVM, VM settings, the guest image and the
`runner` volume. It shares the `exec` network with the api and the worker alone, who
alone share the `data` network with Postgres and Redis. Redis requires a password.
With `--runtime`, the exec host runs it and the api and worker expect it.
Usage: `python3 -I tools/check_compose.py [rendered.json] [--runtime name]`.
Stdlib only, so it runs under `python -I`.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path, PurePosixPath
from typing import Any

EXEC_HOST = "exec-host"
CORE_SERVICES = frozenset({"api", "worker", "exec-host", "postgres", "redis"})
TEST_SERVICES = frozenset({"dex", "fakellm", "garage", "garage-init", "slurm"})
RUNNER_VOLUME = "runner"
EXEC_ONLY_ENV = re.compile(r"^(VM_|KVM_GID$)")
# The exec host reads no app setting, no database, Redis, LLM key or backends file.
EXEC_HOST_FORBIDDEN_ENV = re.compile(r"^PYPSA_APP_")
FORBIDDEN_TARGET = "/etc/pypsa-app"
# Host paths only the exec host may see, the guest image and the VM caches.
EXEC_ONLY_SOURCE = re.compile(r"(^|/)(guest-image|(data|data-exec)/runner)(/|$)")
NETWORK_MEMBERS = {
    "data": frozenset({"api", "worker", "postgres", "redis"}),
    "exec": frozenset({"api", "worker", EXEC_HOST}),
}
# Services that join nothing beyond those networks.
SEALED = frozenset({"postgres", "redis", EXEC_HOST})
REDIS = "redis"
REDIS_PASSWORD_FLAG = "--requirepass"  # noqa: S105 a flag name
# The variable each service reads the runtime from.
RUNTIME_ENV = {
    EXEC_HOST: "EXEC_RUNTIME",
    "api": "PYPSA_APP_RUNS_EXEC_RUNTIME",
    "worker": "PYPSA_APP_RUNS_EXEC_RUNTIME",
}


def _env(service: dict[str, Any]) -> dict[str, Any]:
    env = service.get("environment") or {}
    if isinstance(env, dict):
        return env
    pairs = (str(item).partition("=") for item in env)
    return {key: value for key, _, value in pairs}


def _device_paths(service: dict[str, Any]) -> list[str]:
    paths = []
    for device in service.get("devices") or []:
        if isinstance(device, dict):
            paths.append(str(device.get("source", "")))
        else:
            paths.append(str(device).split(":", 1)[0])
    return paths


def _runner_volume_mounted(service: dict[str, Any]) -> bool:
    return any(
        isinstance(volume, dict)
        and volume.get("type") == "volume"
        and volume.get("source") == RUNNER_VOLUME
        for volume in service.get("volumes") or []
    )


def _volumes(service: dict[str, Any]) -> list[tuple[str, str]]:
    volumes = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict):
            volumes.append(
                (str(volume.get("source", "")), str(volume.get("target", "")))
            )
        else:
            parts = str(volume).split(":")
            volumes.append((parts[0], parts[1] if len(parts) > 1 else ""))
    return volumes


def _exec_only_sources(render: dict[str, Any]) -> list[PurePosixPath]:
    """Return the exec host's bind sources holding the guest image or VM caches."""
    host = render.get("services", {}).get(EXEC_HOST, {})
    return [
        PurePosixPath(source)
        for source, _ in _volumes(host)
        if EXEC_ONLY_SOURCE.search(source.rstrip("/"))
    ]


def _network_violations(name: str, service: dict[str, Any]) -> list[str]:
    if service.get("network_mode"):
        return [f"{name}: network_mode bypasses the network split"]
    # Compose puts a service that names no network on `default`.
    joined = set(service.get("networks") or ["default"])
    required = {n for n, members in NETWORK_MEMBERS.items() if name in members}
    refused = joined - required
    if name not in SEALED:
        refused &= NETWORK_MEMBERS.keys()
    return [f"{name}: missing from network {n}" for n in sorted(required - joined)] + [
        f"{name}: must not join network {n}" for n in sorted(refused)
    ]


def _requires_password(service: dict[str, Any]) -> bool:
    command = service.get("command") or []
    argv = shlex.split(command) if isinstance(command, str) else command
    if REDIS_PASSWORD_FLAG not in argv:
        return False
    # Redis takes the last occurrence, and reads a leading `--` as the next flag.
    after = argv[len(argv) - argv[::-1].index(REDIS_PASSWORD_FLAG) :]
    return bool(after and after[0].strip()) and not after[0].startswith("--")


def _runtime_violations(services: dict[str, Any], runtime: str) -> list[str]:
    return [
        f"{name}: env {key} is not {runtime}"
        for name, key in RUNTIME_ENV.items()
        if name in services and _env(services[name]).get(key) != runtime
    ]


def check(render: dict[str, Any], runtime: str | None = None) -> list[str]:
    """Return one line per violation in a rendered compose model."""
    violations = []
    protected = _exec_only_sources(render)
    services = render.get("services", {})
    violations.extend(
        f"services: missing {name}" for name in sorted(CORE_SERVICES - services.keys())
    )
    violations.extend(
        f"services: unexpected {name}"
        for name in sorted(services.keys() - CORE_SERVICES - TEST_SERVICES)
    )
    if runtime is not None:
        violations.extend(_runtime_violations(services, runtime))
    for name, service in services.items():
        violations.extend(_network_violations(name, service))
        # The value stays out of the message.
        if name == REDIS and not _requires_password(service):
            violations.append(f"{name}: command sets no {REDIS_PASSWORD_FLAG} password")
        if name != EXEC_HOST:
            if _runner_volume_mounted(service):
                violations.append(f"{name}: runner volume outside {EXEC_HOST}")
            if "/dev/kvm" in _device_paths(service):
                violations.append(f"{name}: /dev/kvm device outside {EXEC_HOST}")
            violations.extend(
                f"{name}: env {key} outside {EXEC_HOST}"
                for key in _env(service)
                if EXEC_ONLY_ENV.match(key)
            )
            for source, _ in _volumes(service):
                if source.rstrip("/").endswith("guest-image"):
                    violations.append(
                        f"{name}: guest-image volume {source} outside {EXEC_HOST}"
                    )
                    continue
                # A parent bind carries the exec-host-only path with it.
                path = PurePosixPath(source)
                if path.is_absolute() and any(
                    p == path or path in p.parents for p in protected
                ):
                    violations.append(
                        f"{name}: volume {source} contains an {EXEC_HOST}-only path"
                    )
            continue
        violations.extend(
            f"{name}: env {key} must not be set"
            for key in _env(service)
            if EXEC_HOST_FORBIDDEN_ENV.match(key)
        )
        violations.extend(
            f"{name}: volume targeting {FORBIDDEN_TARGET} ({target})"
            for _, target in _volumes(service)
            if target == FORBIDDEN_TARGET or target.startswith(FORBIDDEN_TARGET + "/")
        )
    return violations


def main(argv: list[str]) -> int:
    """Check the render file named in `argv` (or stdin) and return the exit code."""
    parser = argparse.ArgumentParser(prog="tools/check_compose.py")
    parser.add_argument("render", nargs="?", type=Path)
    parser.add_argument("--runtime")
    args = parser.parse_args(argv[1:])
    if args.render:
        render = json.loads(args.render.read_text())
    else:
        render = json.load(sys.stdin)
    violations = check(render, args.runtime)
    for line in violations:
        sys.stderr.write(line + "\n")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
