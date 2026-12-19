# Claude usage dashboard

See what Claude has done on this computer: cost at API prices, tokens, lines of code, type of work and unused plan capacity. View it by week, month, year or all time, for every project or just one.

It reads the session logs that Claude Code and the Claude desktop app already keep. Nothing leaves your computer.

## Run it

You need Python 3.8 or later. There is nothing else to install.

- **Windows:** double-click `start.bat`
- **macOS or Linux:** run `./start.sh`
- **Any system:** run `python dashboard.py`

The dashboard opens at http://localhost:8377. The first start reads all your logs, which can take a little while. Later starts read only what changed. Press Ctrl+C in the window to stop it.

To use it on another computer, clone this repository there and start it the same way. Each computer shows its own usage.

| Option | What it does |
|---|---|
| `--port 9000` | Use another port |
| `--no-browser` | Don't open the browser |
| `--logs FOLDER` | Also read session logs from this folder |

## What the numbers mean

**Cost at API prices** is what the same tokens would have cost through Anthropic's API. On a subscription you don't pay this. Prices are in `usage/pricing.json`, with the date they were checked. When a new model comes out, add a line there. The dashboard tells you if a price is missing.

**Lines of code** counts lines Claude added to code files, including edits by helper agents and files written through the shell. Rewriting a line counts again. Scripts in temporary folders are included and also shown separately. Code run directly without saving a file is not counted, and neither are files that Claude's scripts generate.

**Type of work** is a guess for each project, based on its name, session titles, file types and the libraries used. Change it in the Projects table if it's wrong.

**Unused plan capacity** is an estimate. Anthropic shows the weekly limit only as a percentage, never in tokens or dollars. The dashboard takes your busiest week as the value of a full week, because your plan allowed at least that much. Two things make it better:

- In **Plan settings**, enter the weekly percentage and reset time from Claude's usage page. If that implies a higher limit, the dashboard uses it.
- If your plan changed, or you know a better figure, set the value of a full week yourself.

The logs don't include Claude chat, cloud sessions or your other computers, but they all use the same weekly limit. Without a percentage reading for a week, its unused amount is probably too high.

## Why the total may differ from other tools

- Claude logs one reply as several lines while it streams. Adding them all up counts the same tokens repeatedly. This dashboard counts each reply once.
- Some requests, such as conversation summaries, never reach the log. Recent versions of Claude record their own running total, and the dashboard adds the difference. Older sessions don't have that record, so their cost is slightly low.

## Where your data is kept

Your history and settings are in `.claude-usage-dashboard` in your home folder, not in this repository, so your project names don't end up on GitHub.

## Keep a full history

By default, Claude Code deletes terminal and VS Code sessions after 30 days. Sessions from the desktop app are kept. The dashboard keeps the numbers it has already read, even after a session is deleted.

On a new computer, run the dashboard once **before** you open Claude. The cleanup runs after a Claude session starts, so older sessions may still be there to count.

Then do one of these:

- Open the dashboard at least once a month.
- Tell Claude Code to keep sessions for longer, such as 365 days. Add this line inside the outer braces of `.claude/settings.json` in your home folder:

  ```json
  "cleanupPeriodDays": 365,
  ```

  If the file doesn't exist, create it with this content:

  ```json
  {
    "cleanupPeriodDays": 365
  }
  ```

  The setting applies only to that computer. Longer history takes more disk space, and sessions that are already deleted don't come back.

## Tests

```
python -m unittest discover tests
```
