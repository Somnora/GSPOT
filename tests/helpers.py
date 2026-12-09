"""Shared fixtures for the G-Spot test suite (not a test module itself)."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional


def iso_in(minutes: int) -> str:
    """An RFC3339 timestamp the given number of minutes from now."""
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def config_helper_payload(
    project: Optional[str] = "proj-a",
    account: Optional[str] = "me@example.com",
    token: Optional[str] = "ya29.a-plausible-access-token",
    expiry_minutes: Optional[int] = 45,
) -> Dict[str, Any]:
    """
    Parsed `gcloud config config-helper --format=json` output.

    Pass None for any field to leave it out, the way gcloud does for an unset
    property or a missing credential.
    """
    core: Dict[str, Any] = {}
    if project is not None:
        core["project"] = project
    if account is not None:
        core["account"] = account

    credential: Dict[str, Any] = {}
    if token is not None:
        credential["access_token"] = token
    if expiry_minutes is not None:
        credential["token_expiry"] = iso_in(expiry_minutes)

    return {
        "configuration": {"active_configuration": "default", "properties": {"core": core}},
        "credential": credential,
    }
