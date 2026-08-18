"""Enforce the one-test-per-process contract for fork-isolated pytest runs."""

from __future__ import annotations

import http.client
import os
import urllib.parse
import uuid


COLLECTION_PROCESS_ID = os.getpid()
TEST_AGENT_SESSION_ISOLATION = "DD_TEST_AGENT_SESSION_ISOLATION"
TEST_SESSION_HEADER_ENV = "_DD_TRACE_WRITER_ADDITIONAL_HEADERS"
TEST_SESSION_HEADER = "X-Datadog-Test-Session-Token"
_active_test_agent_session: tuple[str, str, str | None] | None = None


def _test_agent_request(agent_url: str, path: str, token: str) -> None:
    parsed = urllib.parse.urlparse(agent_url)
    if parsed.scheme != "http" or not parsed.hostname:
        raise RuntimeError(f"Test-agent session isolation requires an HTTP URL, got {agent_url!r}")
    query = urllib.parse.urlencode({"test_session_token": token})
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
    try:
        connection.request("GET", f"{path}?{query}", headers={TEST_SESSION_HEADER: token})
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise RuntimeError(f"Test-agent request {path} failed with status {response.status}: {body!r}")
    finally:
        connection.close()


def _with_test_session_header(value: str, token: str) -> str:
    headers = [
        part for part in value.split(",") if part and part.partition(":")[0].lower() != TEST_SESSION_HEADER.lower()
    ]
    headers.append(f"{TEST_SESSION_HEADER}:{token}")
    return ",".join(headers)


def pytest_runtest_setup(item) -> None:
    global _active_test_agent_session

    # AIDEV-NOTE: pytest-forked imports this plugin before forking each test.
    # Matching PIDs mean isolation was requested but the test stayed in its worker.
    if os.getpid() == COLLECTION_PROCESS_ID and os.getenv("DD_TEST_ISOLATED_CHILD") != "1":
        raise RuntimeError("Test isolation failed: test is running in the pytest collection process")
    if item.get_closest_marker("testagent_session") is None:
        return
    if os.getenv(TEST_AGENT_SESSION_ISOLATION) != "1":
        raise RuntimeError("Test requires an isolated test-agent session, but the suite did not enable one")
    agent_url = os.getenv("DD_TRACE_AGENT_URL")
    if not agent_url:
        raise RuntimeError("Test-agent session isolation requires DD_TRACE_AGENT_URL")

    token = f"pytest-{uuid.uuid4().hex}"
    previous_headers = os.getenv(TEST_SESSION_HEADER_ENV)
    _test_agent_request(agent_url, "/test/session/start", token)
    os.environ[TEST_SESSION_HEADER_ENV] = _with_test_session_header(previous_headers or "", token)
    _active_test_agent_session = (agent_url, token, previous_headers)


def pytest_runtest_teardown(item) -> None:
    global _active_test_agent_session

    if _active_test_agent_session is None:
        return
    agent_url, token, previous_headers = _active_test_agent_session
    try:
        _test_agent_request(agent_url, "/test/session/clear", token)
    finally:
        if previous_headers is None:
            os.environ.pop(TEST_SESSION_HEADER_ENV, None)
        else:
            os.environ[TEST_SESSION_HEADER_ENV] = previous_headers
        _active_test_agent_session = None
