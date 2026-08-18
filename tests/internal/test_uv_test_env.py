import json
import pathlib
import subprocess
import sys
import types
from unittest import mock

import pytest


_SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "uv_test_env.py"


@pytest.fixture(scope="module")
def uv_test_env_mod():
    module = types.ModuleType("uv_test_env")
    module.__file__ = str(_SCRIPT_PATH)
    exec(compile(_SCRIPT_PATH.read_text(), str(_SCRIPT_PATH), "exec"), module.__dict__)
    return module


def _instance(command="pytest {cmdargs} tests/tracer"):
    return {
        "command": command,
        "env": {"DD_TRACE_ENABLED": "false"},
        "full_packages": "pytest==8.4.2",
        "hash": "abc1234",
        "ident": "tracer",
        "name": "tracer",
        "packages": "pytest",
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "python_version": ".".join(str(part) for part in sys.version_info[:3]),
    }


def test_prepare_dependencies_uses_uv_and_reuses_matching_prefix(uv_test_env_mod, monkeypatch, tmp_path):
    lock = tmp_path / "requirements.txt"
    lock.write_text("ddtrace==2.20.1\npytest==8.4.2\n")
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setattr(uv_test_env_mod, "PREFIX_ROOT", tmp_path / "prefixes")
    run = mock.Mock()
    monkeypatch.setattr(uv_test_env_mod.subprocess, "run", run)
    metadata = {
        "base_digest": "base-v1",
        "hash": "abc1234",
        "python": "3.12",
        "requirements": "requirements.txt",
        "uv": "/test/bin/uv",
        "uv_version": "0.12.5",
    }

    prefix = uv_test_env_mod.prepare_dependencies(metadata)
    assert prefix == tmp_path / "prefixes" / "py3.12" / "abc1234"
    effective_requirements = prefix / ".dd-uv-requirements.txt"
    assert effective_requirements.read_text() == "pytest==8.4.2\n"
    run.assert_called_once_with(
        [
            "/test/bin/uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--prefix",
            str(prefix),
            "--no-deps",
            "--requirement",
            str(effective_requirements),
        ],
        cwd=tmp_path,
        check=True,
    )

    uv_test_env_mod.prepare_dependencies(metadata)
    run.assert_called_once()

    metadata["uv_version"] = "0.12.6"
    uv_test_env_mod.prepare_dependencies(metadata)
    assert run.call_count == 2

    metadata["isolated_source_builds"] = ["not-installed"]
    uv_test_env_mod.prepare_dependencies(metadata)
    assert run.call_count == 3


def test_prepare_dependencies_rebuilds_isolated_source_packages(uv_test_env_mod, monkeypatch, tmp_path):
    lock = tmp_path / "requirements.txt"
    lock.write_text("pytest==8.4.2\nuwsgi==2.0.31\n")
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setattr(uv_test_env_mod, "PREFIX_ROOT", tmp_path / "prefixes")
    run = mock.Mock()
    monkeypatch.setattr(uv_test_env_mod.subprocess, "run", run)
    metadata = {
        "base_digest": "base-v1",
        "hash": "abc1234",
        "isolated_source_builds": ["uwsgi"],
        "python": "3.13",
        "requirements": "requirements.txt",
        "uv": "/test/bin/uv",
        "uv_version": "0.12.5",
    }

    prefix = uv_test_env_mod.prepare_dependencies(metadata)

    assert run.call_count == 2
    assert run.call_args_list[1] == mock.call(
        [
            "/test/bin/uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--prefix",
            str(prefix),
            "--no-deps",
            "--no-cache",
            "--reinstall",
            "uwsgi==2.0.31",
        ],
        cwd=tmp_path,
        check=True,
    )


def test_prepare_dependencies_resolves_platform_dependencies(uv_test_env_mod, monkeypatch, tmp_path):
    lock = tmp_path / "requirements.txt"
    lock.write_text("filelock==3.19.1\ntorch==2.7.1\n")
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setattr(uv_test_env_mod, "PREFIX_ROOT", tmp_path / "prefixes")
    run = mock.Mock()
    monkeypatch.setattr(uv_test_env_mod.subprocess, "run", run)
    metadata = {
        "base_digest": "base-v1",
        "dependency_resolution_packages": ["torch"],
        "hash": "abc1234",
        "python": "3.12",
        "requirements": "requirements.txt",
        "uv": "/test/bin/uv",
        "uv_version": "0.12.5",
    }

    prefix = uv_test_env_mod.prepare_dependencies(metadata)

    assert run.call_count == 2
    assert run.call_args_list[1] == mock.call(
        [
            "/test/bin/uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--prefix",
            str(prefix),
            "--constraint",
            str(prefix / ".dd-uv-requirements.txt"),
            "torch==2.7.1",
        ],
        cwd=tmp_path,
        check=True,
    )


def test_command_environment_exposes_test_metadata(uv_test_env_mod, monkeypatch, tmp_path):
    prefix = tmp_path / "prefix"
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setattr(uv_test_env_mod.os, "environ", {"PATH": "/bin", "PYTHONPATH": "existing"})

    env = uv_test_env_mod.command_environment(_instance(), prefix)

    assert env["DD_TRACE_ENABLED"] == "false"
    assert env["DD_TEST_ENV_ACTIVE"] == "1"
    assert env["DD_TEST_ENV_ID"] == "abc1234"
    assert env["DD_TEST_PROJECT_ROOT"] == str(tmp_path)
    assert env["VIRTUAL_ENV"] == sys.prefix
    assert env["DD_TEST_SITE_PACKAGES"] == str(uv_test_env_mod._site_packages(prefix))
    assert env["PYTHONPATH"] == uv_test_env_mod.os.pathsep.join(
        (
            str(tmp_path),
            "existing",
            str(uv_test_env_mod._site_packages(prefix)),
            uv_test_env_mod.sysconfig.get_path("purelib"),
        )
    )
    assert env["PATH"].startswith(f"{prefix / 'bin'}{uv_test_env_mod.os.pathsep}")


def test_command_environment_preserves_local_testagent_override(uv_test_env_mod, monkeypatch, tmp_path):
    instance = _instance()
    instance["env"]["DD_TRACE_AGENT_URL"] = "http://testagent:9126"
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setattr(
        uv_test_env_mod.os,
        "environ",
        {"PATH": "/bin", "DD_TEST_AGENT_URL_OVERRIDE": "http://localhost:49152"},
    )

    env = uv_test_env_mod.command_environment(instance, tmp_path / "prefix")

    assert env["DD_TRACE_AGENT_URL"] == "http://localhost:49152"
    assert "DD_TEST_AGENT_URL_OVERRIDE" not in env


def test_format_command_shell_quotes_forwarded_arguments(uv_test_env_mod):
    command = uv_test_env_mod.format_command("pytest {cmdargs} tests/tracer", ["-k", "one or two", "it's"])
    assert command == "pytest -k 'one or two' 'it'\"'\"'s' tests/tracer"


def test_isolate_pytest_command_applies_explicit_policy_to_pytest(uv_test_env_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setenv("DD_TEST_ISOLATION", "fresh-process")

    command = uv_test_env_mod.isolate_pytest_command("pytest -q tests/internal")

    assert command == (f"{sys.executable} {tmp_path / 'scripts' / 'run_isolated_tests.py'} -- -q tests/internal")
    monkeypatch.setenv("DD_TEST_ISOLATION", "forked-process")
    assert uv_test_env_mod.isolate_pytest_command("pytest -q tests/internal") == (
        "pytest -q tests/internal -p scripts.test_process_isolation --forked"
    )
    monkeypatch.setenv("DD_TEST_ISOLATION", "hybrid-process")
    assert uv_test_env_mod.isolate_pytest_command("pytest -q tests/internal") == (
        f"{sys.executable} {tmp_path / 'scripts' / 'run_isolated_tests.py'} --hybrid -- -q tests/internal"
    )
    assert uv_test_env_mod.isolate_pytest_command("python tests/smoke_test.py") == "python tests/smoke_test.py"


@pytest.mark.parametrize(
    "command",
    [
        "python -m pytest -q tests/internal",
        "python -m tests.profiling.run pytest -q tests/profiling",
    ],
)
def test_isolate_pytest_command_handles_module_launchers(uv_test_env_mod, monkeypatch, tmp_path, command):
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setenv("DD_TEST_ISOLATION", "hybrid-process")

    isolated = uv_test_env_mod.isolate_pytest_command(command)

    expected_target = "tests/profiling" if "profiling.run" in command else "tests/internal"
    assert isolated == (
        f"{sys.executable} {tmp_path / 'scripts' / 'run_isolated_tests.py'} --hybrid -- -q {expected_target}"
    )


def test_isolate_pytest_command_preserves_ddtrace_run_wrapper(uv_test_env_mod, monkeypatch, tmp_path):
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setenv("DD_TEST_ISOLATION", "hybrid-process")

    isolated = uv_test_env_mod.isolate_pytest_command(
        "python tests/ddtrace_run.py pytest -q tests/contrib/flask_autopatch"
    )

    assert isolated == (
        f"python tests/ddtrace_run.py {sys.executable} {tmp_path / 'scripts' / 'run_isolated_tests.py'} "
        "--hybrid -- -q tests/contrib/flask_autopatch"
    )


def test_run_environment_runs_all_matching_instances(uv_test_env_mod, monkeypatch, tmp_path):
    monkeypatch.delenv("DD_TEST_ISOLATION", raising=False)
    metadata_path = tmp_path / "metadata.json"
    metadata_path.write_text(
        json.dumps(
            {
                "hash": "abc1234",
                "python": f"{sys.version_info.major}.{sys.version_info.minor}",
                "instances": [_instance(), _instance("python tests/smoke_test.py {cmdargs}")],
            }
        )
    )
    prefix = tmp_path / "prefix"
    monkeypatch.setattr(uv_test_env_mod, "ROOT", tmp_path)
    monkeypatch.setattr(uv_test_env_mod, "prepare_dependencies", lambda metadata: prefix)
    monkeypatch.setattr(
        uv_test_env_mod, "command_environment", lambda instance, path: {"INSTANCE": instance["command"]}
    )
    run = mock.Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0),
            subprocess.CompletedProcess([], 0),
        ]
    )
    monkeypatch.setattr(uv_test_env_mod.subprocess, "run", run)

    result = uv_test_env_mod.run_environment(metadata_path, ["--ddtrace"])

    assert result == 0
    assert [call.args[0] for call in run.call_args_list] == [
        "pytest --ddtrace tests/tracer",
        "python tests/smoke_test.py --ddtrace",
    ]
    assert all(call.kwargs["cwd"] == tmp_path for call in run.call_args_list)
    assert all(call.kwargs["executable"] == "/bin/bash" for call in run.call_args_list)


def test_run_environment_stops_after_failure(uv_test_env_mod, monkeypatch, tmp_path):
    metadata_path = tmp_path / "metadata.json"
    metadata_path.write_text(
        json.dumps(
            {
                "hash": "abc1234",
                "python": f"{sys.version_info.major}.{sys.version_info.minor}",
                "instances": [_instance(), _instance("unreachable {cmdargs}")],
            }
        )
    )
    monkeypatch.setattr(uv_test_env_mod, "prepare_dependencies", lambda metadata: tmp_path / "prefix")
    monkeypatch.setattr(uv_test_env_mod, "command_environment", lambda instance, path: {})
    run = mock.Mock(return_value=subprocess.CompletedProcess([], 17))
    monkeypatch.setattr(uv_test_env_mod.subprocess, "run", run)

    assert uv_test_env_mod.run_environment(metadata_path, []) == 17
    run.assert_called_once()
