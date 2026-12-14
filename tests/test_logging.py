import io
import json
import logging
import sys

import pytest

from app.core.logging import JsonFormatter

pytestmark = pytest.mark.anyio


@pytest.fixture
def request_log():
    """Lines the request middleware writes, parsed from JSON."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("app.request")
    logger.addHandler(handler)
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    finally:
        logger.removeHandler(handler)


async def test_each_request_is_logged_as_json_with_duration_status_and_request_id(client, request_log):
    response = await client.get("/")
    [entry] = request_log()
    assert entry["message"] == "request"
    assert entry["level"] == "INFO"
    assert entry["method"] == "GET" and entry["path"] == "/" and entry["status"] == 200
    assert isinstance(entry["duration_ms"], float) and entry["duration_ms"] >= 0
    assert len(entry["request_id"]) == 32
    assert response.headers["X-Request-ID"] == entry["request_id"]


async def test_client_errors_are_logged_with_their_status(client, request_log):
    response = await client.get("/api/v1/users/me")  # no credentials
    assert response.status_code == 401
    [entry] = request_log()
    assert (entry["status"], entry["path"], entry["level"]) == (401, "/api/v1/users/me", "INFO")


async def test_a_valid_incoming_request_id_is_kept_and_others_are_replaced(client, request_log):
    kept = await client.get("/", headers={"X-Request-ID": "edge-7f3a.42"})
    replaced = await client.get("/", headers={"X-Request-ID": 'x"}\n{"forged": 1'})
    assert kept.headers["X-Request-ID"] == "edge-7f3a.42"
    assert replaced.headers["X-Request-ID"] != 'x"}\n{"forged": 1'
    assert [entry["request_id"] for entry in request_log()] == ["edge-7f3a.42", replaced.headers["X-Request-ID"]]


def test_formatter_writes_one_json_line_with_extras_and_exceptions():
    try:
        raise ValueError("boom")
    except ValueError:
        exc_info = sys.exc_info()
    record = logging.LogRecord("app.x", logging.ERROR, __file__, 1, "failed for %s", ("N-1",), exc_info)
    record.site = "SITE-A"
    line = JsonFormatter().format(record)
    assert "\n" not in line  # the traceback is escaped inside the JSON string
    entry = json.loads(line)
    assert entry["message"] == "failed for N-1"
    assert entry["site"] == "SITE-A"
    assert "ValueError: boom" in entry["exc_info"]
    assert "args" not in entry and "msg" not in entry
