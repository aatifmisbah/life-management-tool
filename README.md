# 📓 Life Management Tool

A personal productivity tool that reads your Apple Notes every morning, analyses them with Claude AI, and delivers a structured daily summary — complete with categorised insights, action items, calendar events, reminders, and an optional email digest.

---

## What it does

Every morning at a time you choose, the tool automatically:

1. **Reads your recent Apple Notes** (last 1–7 days, configurable)
2. **Analyses them with Claude AI** — categorises content, extracts action items, identifies follow-ups
3. **Adds calendar events** to Apple Calendar for anything with a specific date
4. **Creates reminders** in Apple Reminders for time-sensitive tasks
5. **Saves a Markdown summary** to a `summaries/` folder
6. **Emails you the summary** via Apple Mail (optional)

Sample summary output:
```
# Life Management Summary — Monday, April 28, 2026

## 📝 Notes Analysed
- **Project planning** (Work · modified: Apr 27, 2026 · ~340 words)
- **Weekend ideas** (Personal · modified: Apr 26, 2026 · ~120 words)

## 📋 Categorised Summary
### Work
Discussed Q3 roadmap priorities with the team...

## ✅ Action Items & Follow-Ups
- 🔴 **Follow up with Sarah on budget approval**
  - Priority: High | Deadline: 2026-04-30

## 📅 Calendar Events Identified
- **Team offsite** — 2026-05-15 (All Day)

## 🔔 Reminders Identified
- **Review draft proposal** — Due: 2026-04-29 (High)
```

---

## Requirements

- **macOS** 12 (Monterey) or later
- **Apple Notes** — your notes app (built-in)
- **Python 3** — pre-installed on macOS (`/usr/bin/python3`)
- **Anthropic API key** — get one at [console.anthropic.com](https://console.anthropic.com)
- **Xcode Command Line Tools** — for handwriting OCR (optional but recommended)
- **Apple Mail** — configured with at least one account, for email summaries (optional)

---

## Installation

### Step 1 — Download the tool

Clone or download this repository into a folder of your choice:

```bash
git clone https://github.com/YOUR_USERNAME/life-management-tool.git
cd life-management-tool
```

### Step 2 — Install the Python dependency

```bash
pip3 install anthropic --break-system-packages
```

### Step 3 — Get an Anthropic API key

1. Go to [console.anthropic.com](https://console.anthropic.com) and sign up
2. Create an API key
3. Add it to your shell config so it's available in every session:

```bash
# Add this line to ~/.zshrc (or ~/.bash_profile if you use bash)
export ANTHROPIC_API_KEY="sk-ant-..."
```

Then reload your shell:
```bash
source ~/.zshrc
```

### Step 4 — Install Xcode Command Line Tools (for handwriting OCR)

This enables Apple Vision OCR on handwritten notes and sketches. Skip if you don't use handwriting.

```bash
xcode-select --install
```

### Step 5 — Test the tool

Run it manually first to make sure everything works:

```bash
./schedule.sh run --days 3 --dry-run
```

`--dry-run` analyses your notes but does **not** write to Calendar or Reminders. Good for a first test.

If it finds notes and produces a summary, you're ready to set up the schedule.

### Step 6 — Grant macOS permissions

The first time the tool runs it will ask for permission to access:

| App | Why |
|-----|-----|
| **Notes** | Read your notes |
| **Calendar** | Add events |
| **Reminders** | Add reminders |
| **Mail** | Send the summary email |

Click **Allow** for each when the dialog appears. You can also grant them in advance at **System Settings → Privacy & Security → Automation → Terminal (or bash)**.

### Step 7 — Set up the daily schedule

Open `schedule.sh` and set your preferred run time and email at the top of the file:

```bash
SCHEDULE_HOUR=7       # 7 = 7am (24-hour format)
SCHEDULE_MINUTE=30    # 30 = :30
USER_EMAIL="you@example.com"   # leave empty to disable email
```

Then install the schedule:

```bash
./schedule.sh install
```

That's it. The tool will run automatically every morning.

---

## Daily usage

| Command | What it does |
|---------|-------------|
| `./schedule.sh run` | Run now with default settings |
| `./schedule.sh run --days 7` | Analyse the last 7 days of notes |
| `./schedule.sh run --dry-run` | Analyse only, no Calendar/Reminders writes |
| `./schedule.sh run --email you@example.com` | Run and email the summary |
| `./schedule.sh status` | Check if the schedule is active and see recent logs |
| `./schedule.sh install` | Install (or reinstall) the daily schedule |
| `./schedule.sh uninstall` | Remove the daily schedule |

Summaries are saved to the `summaries/` folder as Markdown files named by date (e.g. `summary_2026-04-28.md`).

---

## Configuration

Open `life_manager.py` and edit the configuration block near the top:

```python
# Claude model — sonnet is fast and cost-effective; opus is more thorough
CLAUDE_MODEL = "claude-sonnet-4-6"

# Maximum characters per note sent to Claude (controls cost)
MAX_NOTE_CHARS = 3000

# Maximum images processed per note
MAX_IMAGES_PER_NOTE = 10

# Default calendar to add events to
DEFAULT_CALENDAR = "Home"

# Default Reminders list
DEFAULT_REMINDERS_LIST = "Life Management"
```

To change the run time after installation, edit `SCHEDULE_HOUR` and `SCHEDULE_MINUTE` in `schedule.sh`, then run `./schedule.sh install` again.

---

## How it handles images and handwriting

The tool processes image attachments in your notes using a two-step approach:

1. **Apple Vision OCR** (local, free) — transcribes handwritten text directly on your Mac
2. **Claude Vision** (API) — cross-references the OCR output and describes diagrams or sketches

Processing is capped at 10 images per note to keep runs fast.

---

## iCloud sync detection

Apple Notes can update a note's modification timestamp during an iCloud sync, even when you haven't changed the content. The tool tracks a fingerprint of each note's content and skips notes that haven't actually changed since the last run — so old notes don't appear in your summary just because they synced.

---

## Cost

A typical daily run (2–5 notes, no images) costs roughly **$0.01–0.03** using Claude Sonnet. Notes with images cost slightly more due to Claude Vision calls. Monthly cost is usually under $1.

---

## Troubleshooting

**"No notes found"**
- Make sure Apple Notes has notes dated within the lookback window
- Run `./schedule.sh run --days 7` to look back further

**Calendar / Reminders not being added**
- Open System Settings → Privacy & Security → Automation → bash
- Make sure Calendar and Reminders are checked

**Email not sending**
- Open Mail.app and confirm it can send from your account
- Check that Mail is checked under System Settings → Automation → bash

**ANTHROPIC_API_KEY not set**
- Make sure `export ANTHROPIC_API_KEY="..."` is in your `~/.zshrc`
- Run `source ~/.zshrc` then try again

**Schedule not firing at the right time**
- Make sure your Mac is awake at the scheduled time (check Energy Saver settings)
- Run `./schedule.sh status` to confirm the job is loaded
- Check `logs/life_manager_error.log` for error details

---

## Privacy

All note processing happens through the Anthropic API. Note content is sent to Anthropic's servers for analysis. Review [Anthropic's privacy policy](https://www.anthropic.com/privacy) before use. The tool does not store or transmit your notes anywhere else.

The `summaries/`, `logs/`, and `notes_cache.json` files are excluded from git via `.gitignore` to prevent personal data from being committed accidentally.

---

## License

MIT — free to use, modify, and share.
