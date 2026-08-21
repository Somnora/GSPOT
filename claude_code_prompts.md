# Claude Code prompts for G-Spot

Only **Prompt 1** is required before you post. The rest are optional and independent — run them
in any order, or not at all.

---

## 1. Live verification against a real gcloud (REQUIRED before posting)

Everything I changed is tested against mocks. Nothing has touched a real `gcloud` binary or real
credentials, and the central change assumes a specific output shape from a command Google
documents as not-for-human-consumption. Verify before strangers do.

```
Verify the G-Spot changes against a real gcloud install. Do NOT refactor or add features —
this is a verification pass, and I want findings, not fixes, unless something is outright broken.

1. Run `gcloud config config-helper --format=json` and show me the raw output. Confirm that
   `credential.token_expiry` exists and that gspot/gcloud.py's _parse_expiry_to_minutes()
   handles its exact format. Check the gcloud version too — report it.

2. Confirm `--min-expiry` is a real flag on this gcloud version (`gcloud config config-helper
   --help`). Then test that renewal actually works: note the current token_expiry, run
   `gcloud config config-helper --format=json --min-expiry=55m`, and check whether the expiry
   moved forward. If it doesn't, gspot.gcloud.renew_credentials() is wrong and I need to know.

3. Check whether config-helper writes anything to stderr (a "not intended for use by humans"
   style warning). run_gcloud_command captures it, but tell me if it's noisy.

4. Launch the app: `python main.py --debug`. Confirm the tray icon appears, the menu opens, the
   account/expiry header shows real values, and Developer & Agent Tools > Session Policy shows
   the personal-account variant (my account is a gmail.com address).

5. Test the offline state: turn off wifi, click Refresh Status, confirm the icon goes GRAY and
   not red, and that no re-authentication modal appears. Turn wifi back on and confirm recovery.

6. Test that preferences persist: toggle Auto-Renew off, quit, relaunch, confirm it's still off.
   Show me ~/.config/gspot/config.json.

7. Run the full suite: `python -m unittest discover -s tests -v`. All 77 should pass.

Report what you found. Flag anything where real behavior differs from what the code assumes.
```

---

## 2. The CLI mode (the highest-leverage unbuilt feature)

A meaningful share of the people who'll read your Show HN don't want a tray icon — they want the
check. This also turns the app from "warns you" into "prevents it", which is a better story.

```
Add a headless mode to G-Spot. Keep it small and don't touch the tray code paths.

1. `python main.py --status` prints a human-readable one-line summary.
   `python main.py --status --json` prints machine-readable JSON: state, account, project,
   token_expiry_minutes, adc_valid, user_valid, network_reachable.

2. `python main.py --check --min-minutes N` exits 0 if the token has at least N minutes left,
   exits 1 otherwise, printing a short reason to stderr. This is meant to gate an agent run:
   `python main.py --check --min-minutes 30 || python main.py --renew`

3. `python main.py --renew` calls gspot.gcloud.renew_credentials() and exits 0/1 on the result.

Requirements:
- These must NOT import gspot.app or pystray — someone running this over SSH has no display,
  and importing pystray on a headless box raises. Verify by running with DISPLAY unset.
- Reuse fetch_full_status() and renew_credentials(); don't duplicate the gcloud logic.
- Add unit tests to tests/ covering exit codes for both the pass and fail cases.
- Add a short "Headless / CI usage" section to the README with the preflight one-liner.
```

---

## 3. Account switcher + richer env export

Small, follows patterns already in the codebase.

```
Two additions to G-Spot's Developer & Agent Tools, following the existing submenu pattern in
gspot/app.py (_build_menu, the Switch Project / Switch SDK Profile submenus):

1. Account switcher. `gcloud auth list --format=json` lists credentialed accounts;
   `gcloud config set account EMAIL` switches. The menu header already shows the active account
   but there's no way to change it. Add list_accounts() and set_active_account() to
   gspot/gcloud.py with unit tests, and a "Switch Account" submenu marking the active one.

2. Extend generate_agent_env_export() in gspot/gcloud.py. It currently emits four exports.
   Check current Google docs for what Vertex/Gemini-based agents actually need — I believe
   GOOGLE_CLOUD_LOCATION and GOOGLE_GENAI_USE_VERTEXAI are the common missing two, but confirm
   against docs rather than taking my word. Update the existing test.

Don't add shell-dialect variants (fish/PowerShell) yet — just get the variables right.
```

---

## 4. Polish pass

Real issues, none urgent, none visible to a casual reader.

```
Four targeted fixes in G-Spot. Small diffs — don't restructure anything.

1. Each poll shells out 6+ times at a 15s timeout each, including `gcloud projects list`, which
   is a network round-trip that's slow on accounts with many projects. Cache the slow, rarely-
   changing calls (projects, configurations, billing) and refresh them on demand or every Nth
   poll rather than every poll. Keep the auth checks on every poll.

2. No sleep/wake handling. _worker_loop in gspot/app.py uses _refresh_event.wait(timeout=...),
   which returns late after a lid close and leaves stale state showing. Detect a wall-clock jump
   substantially larger than check_interval between polls and force an immediate re-check.

3. _build_menu() rebuilds every closure on every poll, which on macOS can close a menu that's
   open under the cursor. Only rebuild when the displayed values actually changed.

4. gspot/terminal.py builds shell strings for Linux terminals via f-string interpolation and
   uses `start cmd.exe /k "..."` with shell=True on Windows. AUTH_COMMAND is a constant so
   nothing is injectable today, but tighten the quoting anyway.

Run the full test suite after each change.
```

---

## 5. Before you hit submit

Not a Claude Code prompt, just the checklist:

- [ ] **Delete `_to_delete/` from the repo folder** — I had to park two stale git lock files
      there (my sandbox can't delete files on your disk, only move them). Harmless, but don't
      commit it. Add it to `.gitignore` or just remove it.
- [ ] Fix the placeholder GitHub link in the post — it's still `[your-username]`.
- [ ] Commit and push; the repo is still at one commit.
- [ ] Consider a screenshot or short GIF of the tray menu. Show HN posts with a visual do
      noticeably better, and your menu is the whole product.
- [ ] Re-read the caveats paragraph in the draft post and make sure it still matches the code
      after prompt 1's findings.
