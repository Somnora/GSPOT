# G-Spot — improvement notes

Written after reading all ~1,600 lines. Ordered by "what would I fix before more people look at this."

---

## 0. The session-length question

**You can't change it from the app.** Session length for Google Cloud — which explicitly covers
the gcloud CLI and ADC — is a Google Workspace / Cloud Identity **admin** setting, not a
per-user or per-machine one. There is no gcloud flag, config property, or file that changes it.

- **Where it lives:** Admin console → Security → Access and data control → Google Cloud session control
- **Direct URL:** `https://admin.google.com/ac/security/reauth/admin-tools`
- **Range:** 1 to 24 hours, or "session never expires"
- **Requires:** Security Settings administrator privilege
- **Confirmed by Google:** "The credentials provided by local Application Default Credentials
  (ADC) files also expire when the session expires."
- **Separate, non-configurable:** sensitive actions (billing, IAM changes) force reauth after
  15 minutes regardless. Nothing you can do about that one.
- **Does not exist for personal @gmail.com accounts.** No Workspace org, no session policy.

So the **button is the right call, and it's a better feature than the setting would have been** —
it turns a mysterious recurring failure into "oh, my admin set this to 4 hours."

Suggested behavior, since a dumb link would be worse than nothing:

```
Developer & Agent Tools
  └── Session Policy
        ├── Open Session Length Settings…        (Workspace domains)
        ├── Why does my session expire?          (docs link, always shown)
        └── "Personal account — no session policy applies"   (gmail.com, disabled)
```

Gate it on the domain of `status.active_account`. If it's `gmail.com` / `googlemail.com`, show
the disabled explainer instead of a link that will only ever produce "You do not have access to
this page." For Workspace domains, still tooltip it as *requires admin privileges* — most
developers are not their own Workspace admin, and the useful outcome is often "now I know what
to ask IT for."

Second link worth adding for org-level GCP admins: Access Context Manager session controls,
which does the same thing scoped to a Cloud org rather than a Workspace domain.

---

## 1. Broken or claimed-but-not-true

**Auto-renew does not renew anything.** `app.py:229–241` checks the ≤10 minute threshold and
sends a notification that says "Auto-renewal active." No renewal occurs. The real fix is small —
see §2, `config-helper` does it as a side effect.

**Toggles don't survive a restart.** `auto_renew_enabled` and `popup_alerts_enabled` live on the
`GSpotStatus` dataclass, which `fetch_full_status()` replaces wholesale on every poll. You hand-copy
exactly two fields forward at `app.py:214–215`, which works within a session and loses everything
on quit. These are preferences, not status — they want a `~/.config/gspot/config.json`, along with
`check_interval` so `--interval` isn't the only way to set it.

**The Health Doctor's output goes into a toast.** It gathers nine fields and then crams four of
them into a desktop notification that macOS truncates and auto-dismisses. This is the most
impressive thing the app does and currently the least usable. Give it a real window, or write the
report to a temp file and open it, or at minimum copy the full text to the clipboard.

**Billing uses `gcloud beta billing`.** That's GA as `gcloud billing` now; the beta surface can
prompt to install a component. It also runs on *every* 5-minute poll for a value that changes
approximately never.

---

## 2. The single highest-leverage code change

`gcloud config config-helper --format=json` returns the access token **and** `token_expiry`, and
**forces a refresh as a side effect**. One call replaces three of your current ones and fixes two
separate problems:

- Kills the tokeninfo HTTP request that puts a live access token in a URL query string
  (`gcloud.py:117`) — tokens in URLs end up in logs, and that endpoint is documented for
  debugging, not steady-state polling
- Gives you a real auto-renew implementation for free: call it, the token refreshes, done

Right now each poll shells out six-plus times (`print-access-token` ×2, `config get-value` ×2,
`projects list`, `configurations list`, `billing describe`) at a 15s timeout apiece, plus an HTTPS
round-trip. `projects list` is a network call that gets slow on accounts with many projects.
Cache the slow ones and refresh them on demand or every Nth poll.

---

## 3. Correctness gaps

**Red means three different things.** Expired credentials, gcloud missing, and no network all land
on red. A red icon while you're on a plane is a lie, and it's the kind of thing that trains you to
ignore the icon. `COLOR_GRAY` is already defined in `config.py` and never used — offline state is
sitting right there waiting for you.

**Starting up already-expired is silent.** `handle_state_transition` only fires on GREEN→RED and
GREEN→YELLOW. On launch `previous_state` is `None`, so if you open your laptop in the morning with
dead credentials — the single most common case — you get no notification and no popup. Just a red
icon you may not look at for an hour.

**No sleep/wake detection.** `_refresh_event.wait(timeout=300)` returns late after a lid close, and
you show stale state until the next tick. Detecting a large wall-clock jump between polls and
forcing an immediate re-check is maybe 5 lines, and this app's entire premise is "I stepped away."

**Menu rebuilds on every poll.** `_build_menu()` reconstructs every closure every 5 minutes. On
macOS this can close a menu that's open under the user's cursor. Only rebuild when something
actually changed.

**Minor:** the PowerShell modal (`notifications.py:93`) interpolates `message` into a
single-quoted PS string without escaping single quotes — an apostrophe in a project name breaks
the dialog on Windows.

---

## 4. Features that would change what this is

**A headless status command.** `main.py --status --json` printing state, account, project and
minutes-remaining. This is the one I'd actually build first. It makes the app scriptable: tmux
status bar, shell prompt, CI preflight — and a meaningful share of the people who'd read your
Show HN don't want a tray icon at all, they want the check.

**A preflight gate.** The honest fix for your original problem isn't a tray icon warning you, it's
never starting a 40-minute agent run with 12 minutes on the clock:

```bash
gspot check --min-minutes 30 || gspot renew
```

Drop that in your agent's startup and the failure mode disappears rather than getting announced.
This is the strongest product idea in the repo and it's about 30 lines on top of what you have.

**An account switcher.** You have a project switcher and a config switcher, but the menu header
shows the *account* and there's no way to change it. `gcloud auth list` gives you the credentialed
accounts, `gcloud config set account` switches. Anyone juggling work and personal GCP wants this,
and it follows your existing submenu pattern exactly.

**Better env export.** Currently emits four `export` lines. Worth adding: `GOOGLE_CLOUD_LOCATION`
and `GOOGLE_GENAI_USE_VERTEXAI=true`, which Gemini/Vertex-based agents (Antigravity included)
generally want — confirm against current docs before shipping. And fish/PowerShell variants, or a
"write .env here" action, since half the value is not hand-editing this per project.

**Menu bar text on macOS.** Showing `48m` as text next to the icon is what you actually want, and
pystray can't do it. Would mean rumps or PyObjC on the mac path. Probably not worth it yet, but
it's the natural ceiling of this design.

---

## 5. On getting Claude to take a pass

Yes — but scoped, and not as "improve this app."

An open-ended improvement pass is how a project ends up with nine feature bullets where one of
them is a notification that lies about renewing your token. The README already describes an app
slightly better than the one in the repo. Another broad pass widens that gap.

The pass worth running is narrow and verifiable: fix §1, make the `config-helper` change in §2,
add the session-policy button, add `--status --json`. Every one of those has a definition of done
you can check, and three of them delete code or claims rather than adding them.
