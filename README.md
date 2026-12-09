# G-Spot
### Google Status, Project, & Optimization Tool

[![CI](https://github.com/Somnora/GSPOT/actions/workflows/ci.yml/badge.svg)](https://github.com/Somnora/GSPOT/actions/workflows/ci.yml)

> **"Hard to find, but keeps everything running smoothly."**

G-Spot is a lightweight, cross-platform system tray application for macOS, Windows, and Linux that continuously monitors Google Cloud SDK authentication, tracks active GCP project configurations, inspects billing, and prevents AI coding agents (Gemini, Claude Code, Cursor, Copilot, LangChain, etc.) from timing out due to expired OAuth or Application Default Credentials (ADC).

---

## Features

### Essential Tray Functions (Root Menu)
- **Dynamic GCP-Inspired Generic Cloud Icon System (Pillow ImageDraw):**
  - Programmatically rendered in Python using Pillow without using official trademarked logos.
  - Dynamically colored based on credential status using Google's signature color palette:
    - **Solid Green (`#34A853`):** Both User (`gcloud auth`) and ADC (`application-default`) tokens are active.
    - **Solid Yellow (`#FBBC05`):** Partial authentication (only one set of tokens is active).
    - **Solid Red (`#EA4335`):** Both tokens are expired, missing, or disconnected.
    - **Solid Blue (`#4285F4`):** Initializing / actively refreshing.
    - **Solid Gray (`#80868B`):** Offline — no network reachable, so credential status is unknown. Distinguished from Red deliberately: a red icon on a plane is a false alarm, and false alarms train you to ignore the icon.
- **Dynamic Tooltips:** Hover displays `G-Spot: Active`, `G-Spot: Partial Auth`, `G-Spot: Expired`, or `G-Spot: Offline (no network)` alongside the active project ID (e.g. `G-Spot: Active (my-project-id)`).
- **Identity & Token Expiry Header:** Shows the authenticated Google account email and remaining token lifetime (e.g., `Account: dev@company.com (~48m left)`).
- **Proactive Desktop Notifications & Interactive Modal Popups:**
  - Fires native OS desktop notification banners whenever authentication drops from Green to Yellow/Red — **and on the first check after launch**, since opening your laptop to a session that died overnight is the most common way this bites you.
  - Stays quiet when the cause is simply no network: G-Spot will not ask you to re-authenticate against a server it can't reach.
  - Automatically pops up an **Interactive System Modal Alert Dialog** with a 1-click `[Re-Authenticate Now]` action button when authentication is lost, immediately opening the terminal login flow.
  - Toggled under **Preferences → Popup on Auth Loss**, with an instant preview action `Test Auth Loss Popup Now`.
- **One-Click Re-Authentication:** "Connect All (User + ADC)" launches your native terminal emulator (`Terminal.app` on macOS, Command Prompt / PowerShell on Windows, or standard Linux emulators) to run `gcloud auth login && gcloud auth application-default login` interactively.
- **Instant Project Switcher:** Switch your active `gcloud` project from the tray without opening a shell. The active project and the ones you used most recently (including switches made with `gcloud config set project`) come first, then your 25 newest projects.
- **Time Left in the Menu Bar (macOS):** Turn on **Preferences → Show Time Left in Menu Bar** to see the credential countdown beside the icon (` 48m`, ` 2h`, ` EXP`, ` OFF`). It counts down between polls rather than only changing every few minutes.
- **Cloud Console Launcher:** Quick-jump directly to the Cloud Console dashboard for the currently active project.

### Developer & Agent Tools (Nested Submenu)
To keep the primary tray menu lightweight and clutter-free, pro-developer utilities are housed in the **Developer & Agent Tools** submenu:
- **Copy Agent Env Vars (Export):** Copies the agent environment for the active project to the clipboard, in your OS's shell syntax (PowerShell `$env:` lines on Windows, `export` lines elsewhere). `gspot --env` prints the same thing for scripts:
  ```bash
  export GOOGLE_CLOUD_PROJECT="active-project-id"
  export CLOUDSDK_CORE_PROJECT="active-project-id"
  export VERTEX_AI_PROJECT="active-project-id"
  export GOOGLE_CLOUD_LOCATION="global"
  export GOOGLE_GENAI_USE_VERTEXAI="true"
  export GOOGLE_GENAI_USE_ENTERPRISE="true"
  ```
  `GOOGLE_APPLICATION_CREDENTIALS` is only included when your ADC file is somewhere other than gcloud's default: pointing it at the default changes nothing for the SDKs, and a set variable shadows any later `gcloud auth application-default login`.
- **Run Agent Health Doctor:** Runs a diagnostic scan verifying physical ADC file paths, token expiry, network reachability, the ADC credential type and quota project, gcloud service-account impersonation (`CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT`), and any conflicting environment variables (`GOOGLE_APPLICATION_CREDENTIALS`, `CLOUDSDK_AUTH_ACCESS_TOKEN`). The full report is copied to your clipboard; it doesn't fit in a notification banner.
- **Sync ADC Quota Project to Active Project:** `gcloud config set project` moves the CLI, but Application Default Credentials keep billing and quota-checking against the quota project they were created with, which is a common cause of Vertex AI 403s and of charges landing on the wrong project. The menu item shows whether ADC is in sync and fixes it with `gcloud auth application-default set-quota-project`. Turn on **Preferences → Auto-Sync ADC Quota on Project Switch** to do this every time you pick a project from Switch Project (off by default, because it needs `serviceusage.services.use` on the target project).
- **Switch SDK Profile / Config:** Submenu to list and activate named `gcloud` configuration profiles (`default`, `staging`, `production`).
- **Billing & Spend Snapshot:** Real-time visibility into project billing account linkage and status, with automatic fallback when missing billing IAM permissions.
- **Session Policy:** Direct links to the settings that actually govern how long your credentials live. Token lifetime is not a local setting - session length for Google Cloud (which covers the `gcloud` CLI and ADC, not just the web console) is a Google Workspace admin policy, configurable between 1 and 24 hours by someone holding the Security Settings privilege. G-Spot detects whether your active account belongs to a Workspace domain and either links you to the right admin page or explains why no such policy exists for a personal account.

### Preferences (Submenu)
Every toggle shows a native checkmark, and every change applies immediately and persists:
- **Launch at Login:** Registers G-Spot to start when you log in (see [Launch at Login](#launch-at-login)).
- **Show Time Left in Menu Bar** (macOS): the countdown beside the icon.
- **Check Interval:** Every 1, 2, 5, 10 or 15 minutes. A new choice also shortens the wait already in progress.
- **Auto-Renew Tokens:** A background watcher that performs a real non-interactive refresh (via `gcloud config config-helper --min-expiry`) when the token gets close to expiring. If the refresh does not extend the token, the underlying session has expired and G-Spot says so rather than reporting a success it didn't achieve.
- **Auto-Renew Threshold:** Renew when 5, 10 (default), 15 or 20 minutes remain. Raising it above the time currently left renews straight away.
- **Notify on Auto-Renew:** Off by default, so routine renewals (about one an hour) are only logged. A renewal that fails always notifies, once per expiring session rather than at every poll.
- **Desktop Notifications:** Enable or disable notification banners when credential status changes.
- **Popup on Auth Loss:** Enable or disable the interactive dialog when authentication is lost, with `Test Auth Loss Popup Now` to preview it.
- **Auto-Sync ADC Quota on Project Switch:** See *Sync ADC Quota Project* above.

---

## Installation

### Prerequisites
- [Google Cloud SDK (`gcloud`)](https://cloud.google.com/sdk/docs/install) installed and initialized.

Builds are published on **[GitHub Releases](https://github.com/Somnora/GSPOT/releases/latest)**,
not committed to the repository.

### Windows — Download the `.exe` (Recommended)

1. Download **`GSPOT-<version>-windows.exe`** from the [latest GitHub Release](https://github.com/Somnora/GSPOT/releases/latest).
2. Double-click it to launch. The `.exe` isn't code-signed, so SmartScreen may warn first: choose **More info → Run anyway**.
3. G-Spot will appear in your Windows notification area / taskbar tray (bottom-right near the clock, or inside the `^` overflow menu).
4. Both **left-click** and **right-click** open the status menu and quick switcher.

### macOS — Download the `.dmg` (Recommended)

1. Download **`G-Spot-<version>.dmg`** from the [latest GitHub Release](https://github.com/Somnora/GSPOT/releases/latest). Use v1.0.1 or newer: 1.0.0 crashes on launch on macOS 27.
2. Open the `.dmg` and drag **G-Spot.app** into your **Applications** folder.
3. Launch **G-Spot** from Launchpad or Spotlight. Apple Silicon only.

> **Note:** The app is not notarized, so macOS blocks the first launch. On macOS 15 and later, open **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** next to the G-Spot message.


### As a Python package (`gspot` command)

Requires **Python 3.9+**. Installs the `gspot` command, which runs the tray with no
arguments and the headless commands below with flags:

```bash
pipx install git+https://github.com/Somnora/GSPOT.git
gspot --status
```

`pip install .` from a checkout works the same way.

### From Source (All Platforms)

Requires **Python 3.9+**.

```bash
# 1. Clone the repository
git clone https://github.com/Somnora/GSPOT.git && cd GSPOT

# 2. Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate    # On Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Launch G-Spot
python main.py
```

### Build Standalone Binaries Locally

Run from the repo root; these are the same steps the release workflow runs. The
version in file names and the app's Info.plist comes from `gspot/__init__.py`.

#### Windows (`.exe`):
```powershell
.\scripts\build_windows.ps1        # or .\scripts\build_windows.bat
# Output: dist\GSPOT-<version>-windows.exe
```

#### macOS (`.dmg`):
```bash
pip install -r requirements.txt pyinstaller
python scripts/generate_icns.py   # Generate macOS .icns app icon
pyinstaller G-Spot.spec --noconfirm --clean
bash scripts/build_dmg.sh         # Output: dist/G-Spot-<version>.dmg
```

### Releasing

Bump `__version__` in `gspot/__init__.py`, commit, then push a matching tag
(`git tag v1.0.2 && git push origin v1.0.2`). The release workflow runs the test
suite on macOS, Linux and Windows, builds the `.dmg` and the `.exe`, and attaches
both to a GitHub Release. It refuses to publish if the tag and `__version__`
disagree.

### Command Line Options

`gspot` and `python main.py` take the same flags.

```bash
gspot --help
# Options:
#   -i, --interval SECONDS   Polling check interval in seconds (default: 300 / 5 minutes)
#   --debug                  Enable verbose debug logging
#   -v, --version            Display version information
#
# Headless mode (no tray, no display required):
#   --status                 Print current status and exit 0
#   --json                   With --status, print JSON instead of one line
#   --check                  Exit 0 if user credentials and ADC are valid and at least
#                            --min-minutes remain, else 1
#   --renew                  Force a non-interactive refresh; exit 0 on success
#   --env                    Print agent env vars for the active project
#   --shell SHELL            With --env: posix, fish, powershell or dotenv
#                            (default: powershell on Windows, posix elsewhere)
#   --min-minutes N          Minutes required (--check: 30, --renew: 55)
#   --allow-partial          With --check/--renew, accept user-only or ADC-only auth
```

---

## Headless / CI Usage

`--status`, `--check`, `--renew` and `--env` run without a tray and without a
display. They never import `pystray`, so they work over SSH, in a container, or in
CI where importing a GUI toolkit would raise.

### Preflight gate

The failure this tool exists to prevent is starting a long agent run on a token
that dies halfway through. Gate the run instead of being notified about it:

```bash
gspot --check --min-minutes 30 || gspot --renew
```

Exit 0 means you have at least 30 minutes and can safely start. Exit 1 means the
credential could not be brought up to that mark and only an interactive
`gcloud auth login` (or `gcloud auth application-default login`) will help.

### Claude Code SessionStart hook

Run the same gate whenever a Claude Code session starts, so the agent begins on a
freshly refreshed credential. Add this to `~/.claude/settings.json` (or a
project's `.claude/settings.json`); `gspot` must be on `PATH`, for example via the
`pipx` install above:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "gspot --check --min-minutes 20 || gspot --renew"
          }
        ]
      }
    ]
  }
}
```

A hook can't stop the session from starting. What it buys you is a refresh before
the agent's first Google Cloud call, plus a one-line `ok: ~48m left` or
`renewed: ~59m remaining` on stdout that tells the agent how much time it has.
When both commands fail, the reason (for example `no valid credentials; run
'gcloud auth login'`) is on stderr.

### Agent environment

```bash
eval "$(gspot --env)"                          # bash / zsh
gspot --env --shell fish | source              # fish
gspot --env --shell powershell | Invoke-Expression   # PowerShell
gspot --env --shell dotenv > .env.gcp          # KEY=VALUE for dotenv loaders
```

`--env` reads the active project from local gcloud config, without an auth check or
any network call. With no active project it prints nothing and exits 1, so an
`eval` can't blank out variables you already had set.
### Status

```bash
$ gspot --status
GREEN | you@example.com | my-project | ~42m left | user=ok adc=ok

$ gspot --status --json
{
  "state": "green",
  "account": "you@example.com",
  "project": "my-project",
  "token_expiry_minutes": 42,
  "adc_valid": true,
  "user_valid": true,
  "network_reachable": true,
  "adc_quota_project": "my-project"
}
```

`state` is one of `green`, `yellow`, `red`, `offline`, `searching`. JSON goes to
stdout and diagnostics to stderr, so `--status --json 2>/dev/null` is safe to
pipe straight into `jq`. `--status` always exits 0 — it reports, it does not gate.

`network_reachable` is only actively probed when every auth check has already
failed, so `true` means "not proven unreachable" rather than "just pinged".

`adc_quota_project` is the project ADC calls are billed and quota-checked
against, or `null` when the ADC file sets none. Keys are only ever added to this
object, never renamed or removed.

### Exit codes

| Command | 0 | 1 |
| --- | --- | --- |
| `--status` | always | — |
| `--check` | both credentials valid and at least `--min-minutes` remain | too little time, expired, partial auth, offline, unknown expiry, or no gcloud |
| `--renew` | credential ends with at least `--min-minutes` and ADC is valid | refresh could not reach `--min-minutes`, ADC invalid, or no gcloud |
| `--env` | printed the variables | no active project, or no gcloud |

`--check` fails closed: anything it cannot positively verify is a failure, since
a false pass costs you a dead agent run. That includes partial auth: user
credentials without ADC (or the reverse) exits 1 and names the missing login
command. Pass `--allow-partial` to accept it with a warning on stderr instead.

`--renew` exits 0 when the token was already comfortable and gcloud declined to
refresh it — that is the normal case in the one-liner above, not an error.

---

## Launch at Login

Turn on **Preferences → Launch at Login**. G-Spot registers itself for your user
only, with no admin rights needed:

| Platform | What it writes |
| --- | --- |
| macOS | `~/Library/LaunchAgents/com.somnora.gspot.plist` |
| Windows | a `G-Spot` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` |
| Linux | `~/.config/autostart/gspot.desktop` (respects `XDG_CONFIG_HOME`) |

It registers whichever copy you are running: the app or `.exe`, a source
checkout's `main.py` (with `pythonw.exe` on Windows, so no console window), or
`python -m gspot` for a pip install. On macOS, move G-Spot to Applications first:
a copy still running from the disk image is refused, because it won't be there at
the next login. Turning the option off removes the entry and leaves the running
copy alone. On macOS, launchd restarts G-Spot if it crashes or is killed, but
choosing Quit from the menu stays quit.

Only one tray copy runs at a time. A second launch logs that one is already
running and exits, so an older manual setup can't give you two icons. If you
followed an earlier version of this README, you can delete its entry
(`~/Library/LaunchAgents/com.user.gspot.plist`, or your Startup-folder shortcut
or scheduled task on Windows).

### systemd user service (Linux, optional)

If you'd rather have systemd supervise it, create
`~/.config/systemd/user/gspot.service`:

```ini
[Unit]
Description=G-Spot Background Tray Service
After=graphical-session.target

[Service]
Type=simple
ExecStart=/path/to/G_Spot/.venv/bin/python /path/to/G_Spot/main.py
# on-failure, not always: choosing Quit from the menu should stay quit.
Restart=on-failure
RestartSec=5

[Install]
WantedBy=graphical-session.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now gspot.service
```

---

## Project Architecture

```
G-Spot/
├── .github/
│   └── workflows/
│       ├── ci.yml              # Tests on macOS, Linux and Windows for every push and PR
│       └── release.yml         # Tests, then builds the .dmg and .exe; publishes them on v* tags
├── assets/
│   ├── icons/                  # Monotone SVG icons (active, degraded, expired, actions)
│   ├── preview/                # Pre-rendered PNG previews of each icon state
│   ├── icon.icns               # macOS app icon (generated by scripts/generate_icns.py)
│   └── icon.ico                # Windows app icon (generated by scripts/generate_ico.py)
├── gspot/
│   ├── __init__.py             # Package metadata; __version__ is the single source of the version
│   ├── __main__.py             # `python -m gspot`
│   ├── app.py                  # Pystray tray application loop & menu hierarchy
│   ├── applescript.py          # AppleScript string escaping shared by notifications and terminals
│   ├── autostart.py            # Launch at login: LaunchAgent / HKCU Run key / XDG autostart
│   ├── cli.py                  # The `gspot` command: argument parsing, headless dispatch, tray startup
│   ├── clipboard.py            # Cross-platform clipboard copy helper (pbcopy / clip / xclip)
│   ├── config.py               # State enums, constants, status dataclass
│   ├── gcloud.py               # Subprocess wrappers for auth, ADC, projects, configs, diagnostics
│   ├── headless.py             # --status / --check / --renew / --env; imports no GUI dependencies
│   ├── icons.py                # High-DPI supersampled Pillow tray icon generator
│   ├── instance_lock.py        # Single-instance lock for the tray
│   ├── notifications.py        # Desktop alert dispatcher + interactive modal popups
│   ├── settings.py             # Persisted user preferences (~/.config/gspot/config.json)
│   └── terminal.py             # Native interactive terminal launcher for re-authentication
├── scripts/
│   ├── build_dmg.sh            # Packages dist/G-Spot.app into dist/G-Spot-<version>.dmg
│   ├── build_windows.ps1/.bat  # Builds dist\GSPOT-<version>-windows.exe
│   ├── generate_icns.py        # Renders the app icon into a macOS .icns
│   ├── generate_ico.py         # Renders the app icon into a Windows .ico
│   ├── generate_previews.py    # Renders the PNG icon previews
│   └── run_windows.bat         # Runs G-Spot from source on Windows without a console
├── tests/                      # unittest suite; every gcloud call, OS tool and file write is mocked
├── G-Spot.spec                 # PyInstaller spec for the macOS app
├── GSPOT-Windows.spec          # PyInstaller spec for the Windows .exe
├── main.py                     # Source/PyInstaller entry point; runs gspot.cli.main
├── pyproject.toml              # Package metadata and the `gspot` console script
├── requirements.txt            # Dependencies (pystray, Pillow, plyer)
└── README.md
```

---

## Configuration

Preferences you set from the tray menu (auto-renew, popup alerts, check interval) persist to:

| Platform | Path |
| --- | --- |
| macOS / Linux | `~/.config/gspot/config.json` (respects `XDG_CONFIG_HOME`) |
| Windows | `%APPDATA%\gspot\config.json` |

The file is written atomically and is safe to edit by hand; out-of-range or malformed values fall
back to defaults rather than preventing startup. `--interval` overrides the saved value for a
single run without rewriting it.

The tray logs to `gspot.log` in the same directory (rotated at 2 MB, three old copies kept).
Each start, each stop and its cause (Quit, `SIGTERM`, `SIGHUP`) and each renewal is recorded
with a date and time. If G-Spot is gone from the menu bar and the log just stops, with no stop
line, the process was killed outright (for example `SIGKILL`), which no program can log.

On macOS the app opts out of automatic termination, sudden termination and App Nap (in its
Info.plist and at runtime), since a menu bar app with no windows is exactly what macOS looks
for when reclaiming apps, and App Nap could freeze the poller for minutes.

---

## A note on token lifetime

G-Spot cannot extend how long your credentials last, and neither can any other local tool. Access
tokens live about an hour and refresh transparently; what actually kills a long agent run is the
**session** behind them expiring. That session length is set by a Google Workspace administrator
(Admin console → Security → Access and data control → Google Cloud session control), ranges from
1 to 24 hours, and applies to the `gcloud` CLI and ADC just as much as to the web console. There
is no gcloud flag or config property that changes it.

What G-Spot does instead: refresh while refreshing still works, tell you clearly when it stops
working, and put the relevant admin page one click away under **Developer & Agent Tools → Session
Policy**. Personal `@gmail.com` accounts have no Workspace org and therefore no such policy — the
menu says so rather than linking you to a page you'd get denied on.

---

## Running Tests

```bash
source .venv/bin/activate
python -m unittest discover -s tests -v
```

The suite mocks every `gcloud` invocation, network call and OS tool (osascript, terminals,
clipboard, notify-send), and redirects every file it writes, so it runs without a Google Cloud SDK
installation and without touching your real credentials, preferences or login items. CI runs it on
macOS, Ubuntu and Windows with Python 3.12, and on Ubuntu with Python 3.9.

On Linux without a display, set `PYSTRAY_BACKEND=dummy`: pystray's X11 backend connects to a
display as soon as it is imported.

---

## License
MIT License. Built to keep AI agents authenticated and uninterrupted.
