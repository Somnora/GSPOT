"""Headless entry points for G-Spot: --status, --check and --renew.

This module deliberately imports nothing from gspot.app. A box reached over
SSH has no display, and importing pystray there raises, so the tray and the
CLI must not share an import path. All of the actual gcloud work is delegated
to gspot.gcloud so there is exactly one implementation of it.
"""

import json
import sys
from typing import Any, Dict, Optional, TextIO

from gspot.config import AuthState, GSpotStatus
from gspot.gcloud import fetch_full_status, renew_credentials

EXIT_OK = 0
EXIT_FAIL = 1

# Used when --min-minutes is omitted.
DEFAULT_CHECK_MIN_MINUTES = 30

# --renew without an explicit --min-minutes should actually force a refresh.
# renew_credentials passes this through as `--min-expiry=Nm`, which only
# refreshes when the token is within N minutes of expiring; an access token
# lasts about an hour, so a low value here would make an explicit renew a
# no-op most of the time.
DEFAULT_RENEW_MIN_MINUTES = 55


def _status_payload(status: GSpotStatus) -> Dict[str, Any]:
    """Builds the --json object. Key names are a public contract; don't rename."""
    return {
        "state": status.state.value,
        "account": status.active_account,
        "project": status.active_project,
        "token_expiry_minutes": status.token_expiry_minutes,
        "adc_valid": status.adc_auth_valid,
        "user_valid": status.user_auth_valid,
        # Optimistic: reachability is only probed when every auth check fails,
        # so this means "not proven unreachable" rather than "just pinged it".
        "network_reachable": status.network_reachable,
    }


def _one_line(status: GSpotStatus) -> str:
    """Builds the human-readable one-line summary."""
    if status.token_expiry_minutes is None:
        expiry = "expiry unknown"
    else:
        expiry = f"~{status.token_expiry_minutes}m left"

    return (
        f"{status.state.value.upper()} | {status.active_account} | "
        f"{status.active_project} | {expiry} | "
        f"user={'ok' if status.user_auth_valid else 'no'} "
        f"adc={'ok' if status.adc_auth_valid else 'no'}"
    )


def cmd_status(
    as_json: bool = False,
    stdout: Optional[TextIO] = None,
) -> int:
    """Prints the current status. Always exits 0 - reporting is not gating."""
    out = stdout if stdout is not None else sys.stdout
    status = fetch_full_status()

    if as_json:
        print(json.dumps(_status_payload(status), indent=2), file=out)
    else:
        print(_one_line(status), file=out)

    return EXIT_OK


def cmd_check(
    min_minutes: int = DEFAULT_CHECK_MIN_MINUTES,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """
    Exits 0 when the credential has at least min_minutes left, 1 otherwise.

    Intended to gate an agent run, so anything that leaves the remaining
    lifetime unknown or unusable fails closed rather than waving the run
    through on an optimistic guess.
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    status = fetch_full_status()

    if not status.gcloud_installed:
        print("gcloud CLI not found on PATH", file=err)
        return EXIT_FAIL

    if status.state == AuthState.OFFLINE:
        print("no network reachable; credential status unknown", file=err)
        return EXIT_FAIL

    if status.state == AuthState.RED:
        print("no valid credentials; run 'gcloud auth login'", file=err)
        return EXIT_FAIL

    remaining = status.token_expiry_minutes
    if remaining is None:
        print("token expiry unknown; refusing to assume it is safe", file=err)
        return EXIT_FAIL

    if remaining < min_minutes:
        print(
            f"token has ~{remaining}m left, need {min_minutes}m",
            file=err,
        )
        return EXIT_FAIL

    if status.state == AuthState.YELLOW:
        # Enough time on the clock, but half the credential set is missing -
        # an ADC-based agent will still fail. Worth saying out loud.
        missing = "ADC" if status.user_auth_valid else "user credentials"
        print(f"warning: partial auth, {missing} missing", file=err)

    print(f"ok: ~{remaining}m left (need {min_minutes}m)", file=out)
    return EXIT_OK


def cmd_renew(
    min_minutes: int = DEFAULT_RENEW_MIN_MINUTES,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """
    Forces a non-interactive refresh. Exits 0 when the credential ends up with
    at least min_minutes left, 1 when only an interactive login can help.

    A token that already had plenty of time is not refreshed and is not a
    failure, so success is judged on the time remaining afterwards rather than
    on whether the expiry moved.
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    renewed, minutes_after = renew_credentials(threshold_minutes=min_minutes)

    if renewed:
        print(f"renewed: ~{minutes_after}m remaining", file=out)
        return EXIT_OK

    if minutes_after is not None and minutes_after >= min_minutes:
        print(f"no refresh needed: ~{minutes_after}m remaining", file=out)
        return EXIT_OK

    print(
        "renewal did not extend the credential; the session has likely "
        "expired - run 'gcloud auth login' and "
        "'gcloud auth application-default login'",
        file=err,
    )
    return EXIT_FAIL
