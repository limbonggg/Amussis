"""Hermes control-API helpers for phase transitions and dev tooling."""

from __future__ import annotations

import http.client as _httpclient
import json as _json
import logging
import os as _os

from amussis.base.coercions import coerce_mapping
from amussis.base.config import load_config
from amussis.engine._plan.lifecycle import user_facing_mode

logger = logging.getLogger(__name__)

NON_POSTFLIGHT_PHASES = frozenset({"execute", "scan"})

_HERMES_PORT_DEFAULT = 47823


def _hermes_port_file() -> str:
    """Resolve the Hermes port file for the current HOME, not import-time HOME."""
    return _os.path.expanduser("~/.hermes/control_api.port")


def hermes_available() -> bool:
    """Check if Hermes integration is enabled in config."""
    try:
        config = load_config()
    except (OSError, ValueError):
        return False
    return bool(config.get("hermes_enabled", False))


def _hermes_port() -> int:
    try:
        with open(_hermes_port_file()) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return _HERMES_PORT_DEFAULT


def _hermes_request(
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> dict:
    """Send one request to the loopback control API.

    The endpoint is the fixed ``http://127.0.0.1:<port>`` address below and
    the path is supplied by this module, so there is no URL to parse and no
    scheme to permit. ``http.client`` speaks only plain HTTP to that host:
    unlike ``urlopen`` it cannot follow a redirect, consult a proxy, or be
    steered to ``file:`` or another scheme by a compromised local server.
    """
    connection = _httpclient.HTTPConnection(
        "127.0.0.1", _hermes_port(), timeout=5
    )
    request_headers = {"X-Hermes-Control": "1", **(headers or {})}
    try:
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        payload = response.read()
    finally:
        connection.close()
    return _json.loads(payload)


def hermes_get(path: str) -> dict:
    """GET a Hermes control API endpoint. Stdlib-only, no deps."""
    try:
        return _hermes_request("GET", path)
    except (OSError, _httpclient.HTTPException) as e:
        return {"error": str(e)}


def hermes_send_message(text: str, mode: str = "queue") -> dict:
    """Send a message/command to the running Hermes agent. Stdlib-only, no deps."""
    data = _json.dumps({"text": text, "mode": mode}).encode()
    try:
        return _hermes_request(
            "POST",
            "/sessions/_any/message",
            body=data,
            headers={"Content-Type": "application/json"},
        )
    except (OSError, _httpclient.HTTPException) as e:
        return {"error": str(e)}


def _resolve_hermes_model(phase: str, hermes_models: dict) -> str | None:
    """Resolve a phase to a 'provider:model' string from hermes_models config.

    Lookup: exact phase → 'review' (fallback for non-execute).
    Returns None if no model is configured for this phase.
    """
    spec = hermes_models.get(phase)
    if not spec and phase not in NON_POSTFLIGHT_PHASES:
        spec = hermes_models.get("review")
    return spec or None


def switch_hermes_model(phase: str) -> bool:
    """Switch the running Hermes agent's model based on the phase.

    Reads model mapping from hermes_models in the operator config.
    Returns True if switch was triggered.
    """
    if not hermes_available():
        return False

    try:
        config = load_config()
    except (OSError, ValueError):
        return False

    hermes_models = config.get("hermes_models", {})
    if not hermes_models:
        return False

    spec = _resolve_hermes_model(phase, hermes_models)
    if not spec:
        return False

    try:
        result = hermes_send_message(f"/model {spec}", mode="interrupt")
        if result.get("success"):
            hermes_send_message("continue", mode="queue")
            print(f"🔄 Hermes model → {spec} (mode: {user_facing_mode(phase)})")
            return True
        else:
            logger.debug("Hermes model switch failed: %s", result.get("error", ""))
            return False
    except Exception as exc:
        logger.debug("Hermes model switch skipped: %s", exc)
        return False


_AUTOREPLY_PROMPT = (
    "You are an autonomous code repair agent working through a amussis queue. "
    "After each task, run the next amussis command as instructed. "
    "Do not stop or ask for confirmation — keep going until the queue is empty."
)


def ensure_hermes_autoreply() -> None:
    """Enable autoreply on the Hermes session if not already active.

    Checks the session state via GET /sessions/_any. If autoreply is
    already enabled, does nothing — so it's safe to call on every
    phase transition without clobbering an existing config.
    """
    if not hermes_available():
        return
    try:
        info = hermes_get("/sessions/_any")
        if coerce_mapping(info.get("autoreply")).get("enabled"):
            return
        hermes_send_message(
            f"/autoreply {_AUTOREPLY_PROMPT}",
            mode="queue",
        )
        logger.debug("Hermes autoreply enabled for amussis session")
    except Exception as exc:
        logger.debug("Hermes autoreply check skipped: %s", exc)


__all__ = [
    "NON_POSTFLIGHT_PHASES",
    "ensure_hermes_autoreply",
    "hermes_available",
    "hermes_get",
    "hermes_send_message",
    "switch_hermes_model",
]
