# isro-radar

Private ISRO and SAC recruitment monitor built with Python 3.12, Requests, Beautiful Soup, PyMuPDF, and pytest. Runs locally on Windows PowerShell and on GitHub Actions (Ubuntu) to send private Telegram alerts **only** when a qualifying ECE opportunity opens, changes meaningfully, or needs manual review.

> **Current status**: Built and validated locally with **publishing disabled**, **scheduled delivery disabled**, and **no Telegram messages sent**.

---

## Monitored Official Sources

1. `https://www.isro.gov.in/CurrentOpportunities.html` — listing tabs + linked detail pages + recruitment PDFs (ignores stale `"Open"` status badges when the IST closing date has passed; handles real DOM quirk where `#tabSAC*` reuses `class="advtNum"` for dates).
2. `https://www.isro.gov.in/Careers.html` — recruitment notices, revised schedules, answer keys, admit cards, and results.
3. `https://www.sac.gov.in/careers` — notice paragraphs (`div.text-justify > p`) + `/file/career/` PDFs (percent-encoded cleanly).
4. `https://careers.sac.gov.in/` — live registration windows and application links (regular jobs separated from apprenticeships; records `unverified` gracefully if unreachable).

Playwright is **not** installed because the three reachable sites serve complete HTML server-side (only client-side pagination uses `list.min.js`/DataTables).

---

## Configuration Files

- `config/sources.json` — active 4 sources, polite HTTP rate limits/timeouts/robots settings, and disabled `expansion_inventory` checklist (`VSSC`, `URSC`, `LPSC`, `SDSC SHAR`, `NRSC`, `ISTRAC`, `IPRC`, `HSFC`, `MCF`, `IISU`, `DECU`).
- `config/profile.json` — BE Electronics & Communication (graduating 2027), CGPA `7.80/10`, fresher, India-wide with `SAC` first. Unconfirmed fields (`diploma_branch`, `diploma_class`, `exact_graduation_date`, `valid_gate_score`) are `null`. Both optional toggles (`enable_diploma_technical_assistant`, `enable_apprenticeships`) default to `false`.
- `config/applied_posts.json` — empty initially. Exam, admit card, interview, shortlist, answer key, syllabus, and result alerts are suppressed unless a matching canonical post ID or ad number is listed here.
- `config/examples/` — safe sample copies.

---

## Exact Windows PowerShell Commands

```powershell
# 1. Enter project directory (move to D:\Projects\isro-radar anytime if preferred)
Set-Location 'C:\Users\bansh\.gemini\antigravity\scratch\isro-radar'

# 2. Verify Python 3.12 and Git
py -3.12 --version
git --version

# 3. Create / reuse virtualenv and install pinned dependencies
if (-not (Test-Path '.venv\Scripts\python.exe')) { py -3.12 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 4. Run offline test suite
.\.venv\Scripts\python.exe -m pytest

# 5. Run a live read-only preview (no state written, no Telegram messages sent)
.\.venv\Scripts\python.exe -m isro_radar preview --report-path reports\preview.md

# 6. Inspect preview, then accept baseline ONLY with the printed fingerprint
.\.venv\Scripts\python.exe -m isro_radar baseline --preview-fingerprint <FINGERPRINT>

# 7. Run a local dry-run diff scan (no messages sent, no state written)
.\.venv\Scripts\python.exe -m isro_radar scan --dry-run

# 8. Discover your private Telegram chat ID locally (hidden token prompt; never paste token in chat!)
.\.venv\Scripts\python.exe scripts\get_chat_id.py
```

---

## Private Telegram Setup (Never Share Tokens)

1. In Telegram, open verified `@BotFather`, send `/newbot`, choose a name and username ending in `bot`.
2. Save the token in a password manager. Never paste it into chat, source files, URLs, or screenshots.
3. Open your new bot, press **Start**, and send it a short message.
4. Run `.\.venv\Scripts\python.exe scripts\get_chat_id.py` and enter the token at the hidden prompt (`getpass`). Copy only the printed numeric private chat ID.

---

## GitHub Setup & Activation Sequence (Manual — Not Published Yet)

1. Review `git status` and staged files to ensure `.venv/`, `.env`, `state/`, `reports/`, logs, and downloaded PDFs are excluded.
2. Create an empty **private** GitHub repository named `isro-radar`.
3. Push `main` using Git or GitHub Desktop.
4. Under **Settings → Secrets and variables → Actions**:
   - **Secrets**: add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
   - **Variables**: leave `MONITOR_ENABLED` unset (or `false`) until all acceptance checks pass!
5. Run `.github/workflows/monitor.yml` manually via **Actions → Run workflow** on `main` in order:
   1. **`preview`**: inspect the private Job Summary / `run-report` artifact against your browser. Copy `PREVIEW_FINGERPRINT=<16-hex>`.
   2. **`test-alert`**: confirms Telegram recipient and links with a message marked `TEST`. Leaves state untouched.
   3. **`baseline`**: paste the reviewed `preview_fingerprint`. Saves `state.json` silently to the dedicated `monitor-state` branch (never overwrites an existing baseline unless `allow_rebaseline=true`).
   4. **`scan`**: run twice with no changes. Confirm zero Telegram alerts and check source health timestamps.
6. Only after all checks pass, set repository variable `MONITOR_ENABLED=true` to enable the scheduled cron (`"47 2,8,14 * * *"` UTC = **8:17 AM, 2:17 PM, and 8:17 PM IST**).
   - **Permissions**: top-level workflow and `monitor` job run with `contents: read`; only the `persist-state` job gets `contents: write`. Runs are serialized via `concurrency: group: isro-radar-state`.

---

## Recovery & Troubleshooting

- **`scan` refuses: state file not found**: expected before initial baseline. Run `preview`, review output, then run `baseline` with the printed `PREVIEW_FINGERPRINT`.
- **`baseline` refuses: fingerprint mismatch**: new or changed qualifying posts appeared between `preview` and `baseline`. Review the fresh preview printed in the report before accepting the new fingerprint.
- **`baseline` refuses: existing baseline found**: protects history from accidental resets. Inspect `monitor-state:state.json` first; only pass `--allow-rebaseline` / `allow_rebaseline=true` intentionally.
- **Corrupt `state.json`**: `scan` refuses to overwrite it. Restore the last good commit from the `monitor-state` branch (`git log monitor-state`, `git show <good-sha>:state.json`).
- **Ambiguous Telegram delivery (`ambiguous_events`)**: e.g., read timeout after sending POST. The event is **not** blindly resent to avoid duplicate alerts. Check your Telegram chat:
  - If the message **arrived**, move its `event_id` from `ambiguous_events` to `sent_events` in `state.json` (on `monitor-state`).
  - If it did **not** arrive, move it back to `pending_events` with `status: "pending"` and reset `attempts: 0`.
- **Broken / blocked / empty source**: last known data is preserved automatically and other sources continue. Check the private run summary `Source Health` table. To pause scheduled delivery immediately, set `MONITOR_ENABLED=false`.

---

## Remaining Gaps & Maintenance Notes

- **`https://careers.sac.gov.in/` reachability**: Timed out (`103.99.192.202`) from this Windows network during the 2026-12-29 inspection. The adapter is implemented and records `unverified` cleanly when unreachable; re-verify it from your network and from GitHub Actions (`preview`).
- **Scanned / image-only PDFs**: Detected via PyMuPDF text density and flagged (`flag_for_review`) instead of silently skipped. OCR is intentionally not bundled to keep runtime fast and free-tier friendly.
- **Mixed PDF layout variations**: Complex multi-column tables without `Post Code` / `PC` headings fall back to narrative notice parsing and flag uncertain matches for review; manually verify important notifications near closing dates.
- **Centre expansion**: Only the 4 starter URLs are enabled initially. Expand `expansion_inventory` in `config/sources.json` only after the first end-to-end milestone passes.
- **GitHub Actions scheduling**: Target times (08:17 / 14:17 / 20:17 IST) can be delayed or skipped by GitHub; check official pages directly near critical deadlines and review Actions minutes monthly (keep paid overage disabled).
- **Actions pinning**: `.github/workflows/monitor.yml` uses major tags (`@v4`/`@v5`); consider pinning full commit SHAs later for stricter supply-chain hardening.
