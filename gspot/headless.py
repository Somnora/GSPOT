"""Headless entry points for G-Spot: --status, --check, --renew and --env.

This module deliberately imports nothing from gspot.app. A box reached over
SSH has no display, and importing pystray there raises, so the tray and the
CLI must not share an import path. All of the actual gcloud work is delegated
to gspot.gcloud so there is exactly one implementation of it.
"""

import json
import sys
from typing import Any, Dict, Optional, TextIO

from gspot.config import AuthState, GSpotStatus, normalize_project_id
from gspot.gcloud import (
    default_export_shell,
    fetch_full_status,
    find_gcloud_binary,
    generate_agent_env_export,
    get_active_project,
    renew_credentials,
)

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
        # Added after the original seven keys; null when ADC has none.
        "adc_quota_project": status.adc_quota_project,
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
    # Nothing printed here needs projects, configurations, billing or the
    # account list, so skip those network round-trips entirely.
    status = fetch_full_status(include_slow=False)

    if as_json:
        print(json.dumps(_status_payload(status), indent=2), file=out)
    else:
        print(_one_line(status), file=out)

    return EXIT_OK


def _missing_credential(status: GSpotStatus) -> str:
    """Names the half of a partial credential set that is missing."""
    if status.user_auth_valid and not status.adc_auth_valid:
        return "ADC"
    return "user credentials"


def _login_hint(missing: str) -> str:
    if missing == "ADC":
        return "gcloud auth application-default login"
    return "gcloud auth login"


def cmd_check(
    min_minutes: int = DEFAULT_CHECK_MIN_MINUTES,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
    allow_partial: bool = False,
) -> int:
    """
    Exits 0 when the credential has at least min_minutes left, 1 otherwise.

    Intended to gate an agent run, so anything that leaves the remaining
    lifetime unknown or unusable fails closed rather than waving the run
    through on an optimistic guess. That includes partial auth: an agent on
    the Gen AI / Vertex SDKs reads ADC, so user credentials alone are not
    enough. allow_partial accepts either half, with a warning.
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    # A preflight gate runs before every agent session; it needs auth state
    # and expiry only, never Resource Manager or the Billing API.
    status = fetch_full_status(include_slow=False)

    if not status.gcloud_installed:
        print("gcloud CLI not found on PATH", file=err)
        return EXIT_FAIL

    if status.state == AuthState.OFFLINE:
        print("no network reachable; credential status unknown", file=err)
        return EXIT_FAIL

    if status.state == AuthState.RED:
        print("no valid credentials; run 'gcloud auth login'", file=err)
        return EXIT_FAIL

    if status.state == AuthState.YELLOW and not allow_partial:
        missing = _missing_credential(status)
        print(
            f"partial auth: {missing} missing or expired; run "
            f"'{_login_hint(missing)}' (or pass --allow-partial to accept)",
            file=err,
        )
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
        # Only reachable with allow_partial. Enough time on the clock, but half
        # the credential set is missing - worth saying out loud.
        print(f"warning: partial auth, {_missing_credential(status)} missing", file=err)

    print(f"ok: ~{remaining}m left (need {min_minutes}m)", file=out)
    return EXIT_OK


def cmd_renew(
    min_minutes: int = DEFAULT_RENEW_MIN_MINUTES,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
    allow_partial: bool = False,
) -> int:
    """
    Forces a non-interactive refresh. Exits 0 when the credential ends up with
    at least min_minutes left and ADC is usable, 1 when only an interactive
    login can help.

    A token that already had plenty of time is not refreshed and is not a
    failure, so success is judged on the time remaining afterwards rather than
    on whether the expiry moved - and never on the "renewed" flag alone, which
    says the token moved, not that it moved far enough. allow_partial accepts
    a working user credential when ADC could not be refreshed, as --check does.
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    result = renew_credentials(threshold_minutes=min_minutes)
    minutes_after = result.minutes_after

    if minutes_after is None or minutes_after < min_minutes:
        if minutes_after is not None:
            print(f"credential has ~{minutes_after}m left, need {min_minutes}m", file=err)
        print(
            "renewal did not extend the credential; the session has likely "
            "expired - run 'gcloud auth login' and "
            "'gcloud auth application-default login'",
            file=err,
        )
        return EXIT_FAIL

    if not result.adc_ok:
        if not allow_partial:
            print(
                f"user credential has ~{minutes_after}m left, but ADC could not "
                "be refreshed; run 'gcloud auth application-default login' "
                "(or pass --allow-partial to accept)",
                file=err,
            )
            return EXIT_FAIL
        print("warning: ADC could not be refreshed", file=err)

    if result.user_renewed:
        print(f"renewed: ~{minutes_after}m remaining", file=out)
    else:
        print(f"no refresh needed: ~{minutes_after}m remaining", file=out)
    return EXIT_OK


def cmd_env(
    shell: Optional[str] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """
    Prints the agent env vars for the active project, for
    `eval "$(gspot --env)"` or `gspot --env --shell dotenv > .env.gcp`.

    With no active project it prints nothing and exits 1, so an eval can't
    blank out a GOOGLE_CLOUD_PROJECT that was already set.
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    if find_gcloud_binary() is None:
        print("gcloud CLI not found on PATH", file=err)
        return EXIT_FAIL

    # A local config read: no auth check, no network.
    project = get_active_project()
    if normalize_project_id(project) is None:
        print("no active gcloud project; run 'gcloud config set project <id>'", file=err)
        return EXIT_FAIL

    print(generate_agent_env_export(project, shell=shell or default_export_shell()), end="", file=out)
    return EXIT_OK
