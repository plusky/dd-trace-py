import os

import pytest

from scripts import test_process_isolation


class FakeItem:
    def __init__(self, marker=None):
        self.marker = marker

    def get_closest_marker(self, name):
        return self.marker if name == "testagent_session" else None


def test_default_isolation_runs_test_outside_collection_process():
    assert os.getpid() != test_process_isolation.COLLECTION_PROCESS_ID


def test_isolation_guard_rejects_collection_process(monkeypatch):
    monkeypatch.setattr(test_process_isolation.os, "getpid", lambda: test_process_isolation.COLLECTION_PROCESS_ID)

    with pytest.raises(RuntimeError, match="test is running in the pytest collection process"):
        test_process_isolation.pytest_runtest_setup(FakeItem())


def test_marked_test_gets_unique_test_agent_session(monkeypatch):
    requests = []
    monkeypatch.setattr(test_process_isolation, "_active_test_agent_session", None)
    monkeypatch.setattr(
        test_process_isolation,
        "_test_agent_request",
        lambda url, path, token: requests.append((url, path, token)),
    )
    monkeypatch.setattr(test_process_isolation.uuid, "uuid4", lambda: type("UUID", (), {"hex": "unique"})())
    monkeypatch.setenv("DD_TEST_AGENT_SESSION_ISOLATION", "1")
    monkeypatch.setenv("DD_TRACE_AGENT_URL", "http://testagent:9126")
    monkeypatch.setenv("_DD_TRACE_WRITER_ADDITIONAL_HEADERS", "Other:value,X-Datadog-Test-Session-Token:old")
    item = FakeItem(marker=object())

    test_process_isolation.pytest_runtest_setup(item)
    assert os.environ["_DD_TRACE_WRITER_ADDITIONAL_HEADERS"] == (
        "Other:value,X-Datadog-Test-Session-Token:pytest-unique"
    )
    test_process_isolation.pytest_runtest_teardown(item)

    token = "pytest-unique"
    assert requests == [
        ("http://testagent:9126", "/test/session/start", token),
        ("http://testagent:9126", "/test/session/clear", token),
    ]
    assert os.environ["_DD_TRACE_WRITER_ADDITIONAL_HEADERS"].endswith(":old")
