# G-Spot
### Google Status, Project, & Optimization Tool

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
- **Dynamic Tooltips:** Hover displays `G-Spot: Active`, `G-Spot: Partial Auth`, or `G-Spot: Expired` alongside the active project ID (e.g. `G-Spot: Active (my-project-id)`).
- **Identity & Token Expiry Header:** Shows the authenticated Google account email and remaining token lifetime (e.g., `Account: dev@company.com (~48m left)`).
- **Proactive Desktop Notifications & Interactive Modal Popups:**
  - Fires native OS desktop notification banners whenever authentication drops from Green to Yellow/Red.
  - Automatically pops up an **Interactive System Modal Alert Dialog** with a 1-click `[Re-Authenticate Now]` action button when authentication is lost, immediately opening the terminal login flow.
  - Toggleable via `Popup on Auth Loss: [ON/OFF]` with an instant preview action `Test Auth Loss Popup Now`.
- **One-Click Re-Authentication:** "Connect All (User + ADC)" launches your native terminal emulator (`Terminal.app` on macOS, Command Prompt / PowerShell on Windows, or standard Linux emulators) to run `gcloud auth login && gcloud auth application-default login` interactively.
- **Instant Project Switcher:** View recent projects and switch your active `gcloud` project directly from the tray context menu without opening a shell.
- **Cloud Console Launcher:** Quick-jump directly to the Cloud Console dashboard for the currently active project.

### Developer & Agent Tools (Nested Submenu)
To keep the primary tray menu lightweight and clutter-free, pro-developer utilities are housed in the **Developer & Agent Tools** submenu:
- **Copy Agent Env Vars (Export):** Copies standard shell export statements directly to the system clipboard:
  ```bash
  export GOOGLE_CLOUD_PROJECT="active-project-id"
  export CLOUDSDK_CORE_PROJECT="active-project-id"
  export GOOGLE_APPLICATION_CREDENTIALS="/path/to/application_default_credentials.json"
  export VERTEX_AI_PROJECT="active-project-id"
  ```
- **Run Agent Health Doctor:** Runs a diagnostic scan verifying physical ADC file paths, token expiry, and detecting any conflicting environment variables (`GOOGLE_APPLICATION_CREDENTIALS`, `CLOUDSDK_AUTH_ACCESS_TOKEN`).
- **Switch SDK Profile / Config:** Submenu to list and activate named `gcloud` configuration profiles (`default`, `staging`, `production`).
- **Billing & Spend Snapshot:** Real-time visibility into project billing account linkage and status, with automatic fallback when missing billing IAM permissions.
- **Auto-Renew Tokens:** Toggleable background watcher that automatically triggers token renewal when fewer than 10 minutes remain.

---

## Installation

### Prerequisites
- Python 3.9+
- [Google Cloud SDK (`gcloud`)](https://cloud.google.com/sdk/docs/install) installed and initialized.

### Setup

```bash
# 1. Clone or navigate to the repository
cd /path/to/G_Spot

# 2. Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate    # On Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Launch G-Spot
python main.py
```

### Command Line Options

```bash
python main.py --help
# Options:
#   -i, --interval SECONDS   Polling check interval in seconds (default: 300 / 5 minutes)
#   --debug                  Enable verbose debug logging
#   -v, --version            Display version information
```

---

## Running G-Spot Silently on Startup

To have G-Spot run automatically in the background on system boot without showing a terminal window:

### macOS (LaunchAgent)

1. Create a LaunchAgent plist file at `~/Library/LaunchAgents/com.user.gspot.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.user.gspot</string>
    <key>ProgramArguments</key>
    <array>
        <string>/Users/YOUR_USERNAME/Desktop/G_Spot/.venv/bin/python</string>
        <string>/Users/YOUR_USERNAME/Desktop/G_Spot/main.py</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/gspot.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/gspot.err</string>
</dict>
</plist>
```

2. Load and start the service:
```bash
launchctl load ~/Library/LaunchAgents/com.user.gspot.plist
```

---

### Windows (Startup Folder or Task Scheduler)

#### Method 1: Startup Folder Shortcut (`pythonw.exe`)
1. Press `Win + R`, type `shell:startup`, and hit **Enter**.
2. Right-click in the folder -> **New** -> **Shortcut**.
3. For location, enter:
   ```cmd
   "C:\path\to\G_Spot\.venv\Scripts\pythonw.exe" "C:\path\to\G_Spot\main.py"
   ```
   *(Using `pythonw.exe` runs Python without opening a Command Prompt window).*
4. Click **Next**, name it `G-Spot`, and click **Finish**.

#### Method 2: Task Scheduler
1. Open **Task Scheduler** -> **Create Basic Task**.
2. Trigger: **When I log on**.
3. Action: **Start a program**.
4. Program: `C:\path\to\G_Spot\.venv\Scripts\pythonw.exe`
5. Arguments: `main.py`
6. Start in: `C:\path\to\G_Spot`

---

### Linux (systemd user service or Autostart Desktop Entry)

#### Method 1: Desktop Autostart (`~/.config/autostart`)
Create `~/.config/autostart/gspot.desktop`:
```ini
[Desktop Entry]
Type=Application
Name=G-Spot
Comment=Google Status, Project, & Optimization Tool
Exec=/path/to/G_Spot/.venv/bin/python /path/to/G_Spot/main.py
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
```

#### Method 2: Systemd User Service
1. Create `~/.config/systemd/user/gspot.service`:
```ini
[Unit]
Description=G-Spot Background Tray Service
After=graphical-session.target

[Service]
Type=simple
WorkingDirectory=/path/to/G_Spot
ExecStart=/path/to/G_Spot/.venv/bin/python main.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```
2. Enable and start:
```bash
systemctl --user daemon-reload
systemctl --user enable --now gspot.service
```

---

## Project Architecture

```
G_Spot/
├── assets/
│   └── icons/              # Monotone SVG icons (active, degraded, expired, actions)
├── gspot/
│   ├── __init__.py         # Package metadata & tagline
│   ├── clipboard.py        # Cross-platform clipboard copy helper (pbcopy / clip / xclip)
│   ├── config.py           # State enums (GREEN/YELLOW/RED), polling constants, status dataclass
│   ├── icons.py            # High-DPI supersampled Pillow dynamic tray icon generator
│   ├── gcloud.py           # Subprocess wrappers for auth, ADC, projects, configs, and diagnostics
│   ├── notifications.py    # Cross-platform desktop alert dispatcher with transition filters
│   ├── terminal.py         # Native interactive terminal launcher for re-authentication
│   └── app.py              # Pystray tray application loop & streamlined menu hierarchy
├── main.py                 # CLI entrypoint & argument parsing
├── requirements.txt        # Dependencies (pystray, Pillow, plyer)
├── tests/                  # Unit test suite
│   ├── __init__.py
│   └── test_gcloud.py      # Mocks & assertions for state transitions, billing, and doctor
└── README.md
```

---

## Running Tests

```bash
source .venv/bin/activate
python -m unittest discover -s tests -v
```

---

## License
MIT License. Built to keep AI agents authenticated and uninterrupted.
