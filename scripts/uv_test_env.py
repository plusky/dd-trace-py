from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import sysconfig
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
PREFIX_ROOT = ROOT / ".cache" / "uv-test-prefixes"
INSTALLER_SCHEMA = b"uv-test-env-v4-platform-dependencies"
TEST_AGENT_URL_OVERRIDE = "DD_TEST_AGENT_URL_OVERRIDE"


def _dependency_prefix(metadata: dict[str, Any]) -> Path:
    return PREFIX_ROOT / f"py{metadata['python']}" / metadata["hash"]


def _site_packages(prefix: Path) -> Path:
    paths = {"base": str(prefix), "platbase": str(prefix)}
    return Path(sysconfig.get_path("purelib", vars=paths))


def _lock_digest(
    requirements: Path,
    uv_version: str,
    base_digest: str,
    isolated_source_builds: list[str],
    dependency_resolution_packages: list[str],
) -> str:
    digest = hashlib.sha256(INSTALLER_SCHEMA)
    digest.update(uv_version.encode())
    digest.update(base_digest.encode())
    digest.update(requirements.read_bytes())
    digest.update("\0".join(isolated_source_builds).encode())
    digest.update("\0".join(dependency_resolution_packages).encode())
    return digest.hexdigest()


def _locked_requirement(requirements: Path, package: str) -> str | None:
    normalized = package.lower().replace("_", "-")
    for requirement in requirements.read_text().splitlines():
        if _locked_requirement_name(requirement) == normalized:
            return requirement
    return None


def _effective_requirements(requirements: Path, prefix: Path) -> Path:
    # AIDEV-NOTE: Integration locks may depend on a released ddtrace. Keep its
    # dependencies, but always test the editable branch build from the base.
    lines = [line for line in requirements.read_text().splitlines() if _locked_requirement_name(line) != "ddtrace"]
    effective = prefix / ".dd-uv-requirements.txt"
    effective.write_text("\n".join(lines) + "\n")
    return effective


def _locked_requirement_name(requirement: str) -> str:
    return requirement.partition("==")[0].partition("[")[0].strip().lower().replace("_", "-")


def prepare_dependencies(metadata: dict[str, Any]) -> Path:
    requirements = ROOT / metadata["requirements"]
    if not requirements.is_file():
        raise RuntimeError(f"Missing requirements lock: {requirements}")

    prefix = _dependency_prefix(metadata)
    marker = prefix / ".dd-uv-lock"
    isolated_source_builds = metadata.get("isolated_source_builds", [])
    dependency_resolution_packages = metadata.get("dependency_resolution_packages", [])
    expected_digest = _lock_digest(
        requirements,
        metadata["uv_version"],
        metadata["base_digest"],
        isolated_source_builds,
        dependency_resolution_packages,
    )
    if marker.is_file() and marker.read_text().strip() == expected_digest:
        return prefix

    if prefix.exists():
        shutil.rmtree(prefix)
    prefix.mkdir(parents=True)
    effective_requirements = _effective_requirements(requirements, prefix)
    install = [
        metadata["uv"],
        "pip",
        "install",
        "--python",
        sys.executable,
        "--prefix",
        str(prefix),
        "--no-deps",
    ]
    subprocess.run(
        [*install, "--requirement", str(effective_requirements)],
        cwd=ROOT,
        check=True,
    )
    for package in dependency_resolution_packages:
        requirement = _locked_requirement(requirements, package)
        if requirement is None:
            continue
        # Platform-specific dependencies such as PyTorch's Linux CUDA wheels
        # are absent from locks generated on another platform.
        subprocess.run(
            [
                *install[:-1],
                "--constraint",
                str(effective_requirements),
                requirement,
            ],
            cwd=ROOT,
            check=True,
        )
    for package in isolated_source_builds:
        requirement = _locked_requirement(requirements, package)
        if requirement is None:
            continue
        # AIDEV-NOTE: uWSGI's in-tree objects are not safe across Python ABIs.
        # Rebuilding only affected packages retains the shared download cache.
        subprocess.run(
            [*install, "--no-cache", "--reinstall", requirement],
            cwd=ROOT,
            check=True,
        )
    marker.write_text(expected_digest)
    return prefix


def command_environment(instance: dict[str, Any], prefix: Path) -> dict[str, str]:
    env = os.environ.copy()
    test_agent_url = env.pop(TEST_AGENT_URL_OVERRIDE, None)
    site_packages = str(_site_packages(prefix))
    env.update(instance["env"])
    env.update(
        {
            "DD_TEST_ENV_ACTIVE": "1",
            "DD_TEST_ENV_ID": instance["hash"],
            "DD_TEST_ENV_IDENTITY": instance["ident"],
            "DD_TEST_ENV_NAME": instance["name"],
            "DD_TEST_ENV_PYTHON": instance["python"],
            "DD_TEST_ENV_REQUIREMENTS": instance["packages"],
            "DD_TEST_PROJECT_ROOT": str(ROOT),
            "VIRTUAL_ENV": sys.prefix,
            "DD_TEST_SITE_PACKAGES": site_packages,
        }
    )
    if test_agent_url:
        env["DD_TRACE_AGENT_URL"] = test_agent_url
    current_pythonpath = env.get("PYTHONPATH")
    pythonpath = [str(ROOT)]
    if current_pythonpath:
        pythonpath.append(current_pythonpath)
    pythonpath.extend((site_packages, sysconfig.get_path("purelib")))
    env["PYTHONPATH"] = os.pathsep.join(pythonpath)
    env["PATH"] = os.pathsep.join((str(prefix / "bin"), str(Path(sys.executable).parent), env.get("PATH", "")))
    return env


def format_command(command: str, command_args: list[str]) -> str:
    quoted_args = " ".join(shlex.quote(arg) for arg in command_args)
    return command.format(cmdargs=quoted_args).strip()


def _pytest_command(args: list[str]) -> tuple[list[str], list[str]] | None:
    if args and Path(args[0]).name == "pytest":
        return [], args[1:]
    if len(args) >= 3 and Path(args[0]).name.startswith("python") and args[1:3] == ["-m", "pytest"]:
        return [], args[3:]
    if (
        len(args) >= 4
        and Path(args[0]).name.startswith("python")
        and args[1:4] == ["-m", "tests.profiling.run", "pytest"]
    ):
        return [], args[4:]
    if (
        len(args) >= 3
        and Path(args[0]).name.startswith("python")
        and args[1].endswith("tests/ddtrace_run.py")
        and Path(args[2]).name == "pytest"
    ):
        return args[:2], args[3:]
    return None


def isolate_pytest_command(command: str) -> str:
    isolation = os.getenv("DD_TEST_ISOLATION")
    if isolation not in {"forked-process", "fresh-process", "hybrid-process"}:
        return command
    args = shlex.split(command)
    pytest_command = _pytest_command(args)
    if pytest_command is None:
        return command
    wrapper, pytest_args = pytest_command
    if isolation == "forked-process":
        return shlex.join([*args, "-p", "scripts.test_process_isolation", "--forked"])
    launcher = [sys.executable, str(ROOT / "scripts" / "run_isolated_tests.py")]
    if isolation == "hybrid-process":
        launcher.append("--hybrid")
    return shlex.join([*wrapper, *launcher, "--", *pytest_args])


def run_environment(metadata_path: Path, command_args: list[str]) -> int:
    metadata = json.loads(metadata_path.read_text())
    running_python = f"{sys.version_info.major}.{sys.version_info.minor}"
    if running_python != metadata["python"]:
        raise RuntimeError(f"Environment requires Python {metadata['python']}, got {running_python}")

    prefix = prepare_dependencies(metadata)
    for instance in metadata["instances"]:
        command = isolate_pytest_command(format_command(instance["command"], command_args))
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=command_environment(instance, prefix),
            executable="/bin/bash",
            shell=True,
        )
        if result.returncode:
            return result.returncode
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("metadata", type=Path)
    parser.add_argument("command_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command_args = args.command_args
    if command_args and command_args[0] == "--":
        command_args = command_args[1:]
    return run_environment(args.metadata, command_args)


if __name__ == "__main__":
    raise SystemExit(main())
