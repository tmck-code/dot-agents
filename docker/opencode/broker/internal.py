"""Admin-to-broker internal calls.

The agent broker is the only component that holds the GitHub App key. The
admin service asks it to check installation permissions at lease approval.

Trust: both services already hold ``litellm_keygen_key`` and the agent
container does not. The caller sends an HMAC derived from that key (never the
key itself) in ``X-Internal-Key``. A lease token cannot satisfy it.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

import httpx

from .settings import Settings

CHECK_PATH = "/v1/internal/github/check"
_CONTEXT = b"opencode-broker-internal-v1"


def internal_key(settings: Settings) -> str:
    """Derive the internal-call credential from the shared keygen key."""
    if not settings.litellm_keygen_key:
        return ""
    return hmac.new(
        settings.litellm_keygen_key.encode(), _CONTEXT, hashlib.sha256
    ).hexdigest()


class BrokerUnreachable(RuntimeError):
    """The agent broker could not be reached or answered unexpectedly."""


def check_permissions(
    settings: Settings, resources: list[str], actions: list[str]
) -> dict[str, Any]:
    """Ask the agent broker to check installation permissions."""
    key = internal_key(settings)
    if not key:
        raise BrokerUnreachable("no shared internal key is configured")
    try:
        response = httpx.post(
            f"{settings.broker_internal_url}{CHECK_PATH}",
            json={"resources": resources, "actions": actions},
            headers={"X-Internal-Key": key},
            timeout=settings.request_timeout_seconds * 2,
        )
    except httpx.HTTPError as exc:
        raise BrokerUnreachable(str(exc) or type(exc).__name__) from exc
    if response.status_code != 200:
        raise BrokerUnreachable(f"agent broker returned {response.status_code}")
    return response.json()
