"""Tests for the Hermes loopback control-API transport."""

from __future__ import annotations

import json

import pytest

from amussis.app.commands.helpers import hermes


class _Response:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class _Connection:
    instances: list["_Connection"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.requests = []
        self.response = _Response(b'{"ok": true}')
        self.closed = False
        type(self).instances.append(self)

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


@pytest.fixture()
def fake_transport(monkeypatch):
    _Connection.instances = []
    monkeypatch.setattr(hermes, "_hermes_port", lambda: 47823)
    monkeypatch.setattr(hermes._httpclient, "HTTPConnection", _Connection)
    return _Connection


def test_hermes_get_speaks_loopback_http_only(fake_transport):
    assert hermes.hermes_get("/sessions/_any") == {"ok": True}
    (connection,) = fake_transport.instances
    assert connection.host == "127.0.0.1"
    assert connection.port == 47823
    assert connection.timeout == 5
    (method, path, body, headers) = connection.requests[0]
    assert method == "GET"
    assert path == "/sessions/_any"
    assert body is None
    assert headers["X-Hermes-Control"] == "1"
    assert connection.closed


def test_hermes_send_message_posts_json(fake_transport):
    result = hermes.hermes_send_message("/reset", mode="interrupt")
    assert result == {"ok": True}
    (connection,) = fake_transport.instances
    method, path, body, headers = connection.requests[0]
    assert method == "POST"
    assert path == "/sessions/_any/message"
    assert json.loads(body.decode()) == {"text": "/reset", "mode": "interrupt"}
    assert headers["Content-Type"] == "application/json"
    assert headers["X-Hermes-Control"] == "1"


def test_hermes_connection_errors_become_error_dicts(fake_transport, monkeypatch):
    def failing_connection(host, port, timeout=None):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(hermes._httpclient, "HTTPConnection", failing_connection)
    assert hermes.hermes_get("/sessions/_any") == {"error": "refused"}
    assert hermes.hermes_send_message("/reset") == {"error": "refused"}
