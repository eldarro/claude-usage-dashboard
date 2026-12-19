# Claude usage dashboard

See what Claude has done on one or all of your computers: cost at API prices, tokens, lines of code, type of work and unused plan capacity. View it by week, month, year or all time, for every project or just one.

It reads the session logs that Claude Code and the Claude desktop app already keep. Nothing leaves your computer unless you choose to [combine several computers](#combine-your-computers) through a private repository of your own.

## Run it

You need Python 3.8 or later. There is nothing else to install.

- **Windows:** double-click `start.bat`
- **macOS or Linux:** run `./start.sh`
- **Any system:** run `python dashboard.py`

The dashboard opens at http://localhost:8377. The first start reads all your logs, which can take a little while. Later starts read only what changed. Press Ctrl+C in the window to stop it.

To use it on another computer, clone this repository there and start it the same way. Each computer shows its own usage until you combine them.

| Option | What it does |
|---|---|
| `--port 9000` | Use another port |
| `--no-browser` | Don't open the browser |
| `--logs FOLDER` | Also read session logs from this folder |
| `--connect OWNER/NAME` | [Combine computers](#combine-your-computers) through this private GitHub repository |
| `--name NAME` | What to call this computer, used with `--connect` |
| `--sync` | Upload this computer's results and exit |
| `--estimate-from-git [FOLDER ...]` | Estimate usage whose logs were deleted, from git history, then exit. See below |
| `--author NAME_OR_EMAIL` | With `--estimate-from-git`: also count commits by this name or email as yours |

## Combine your computers

The dashboard can show the usage of all your computers together, or one at a time. Each computer saves its results to a private GitHub repository that belongs to you.

1. In the dashboard, select **Combine computers**.
2. Follow the link to create a private repository on GitHub. The form is already filled in. Leave the repository empty.
3. Enter its name, such as `your-name/pooled-claude-usage`, and select **Connect**.
4. On each other computer, clone and start this dashboard, then connect it to the same repository.

You need [Git](https://git-scm.com) on each computer. On a computer without a screen, use `python dashboard.py --connect your-name/pooled-claude-usage`.

**Your GitHub sign-in stays with Git.** The dashboard doesn't ask for a key or password, and doesn't store one. It runs Git, which uses the sign-in or SSH key you already have. For SSH, enter the address as `git@github.com:your-name/pooled-claude-usage.git`.

**What is uploaded:** project folder names and paths, the address of each project's Git repository, session titles, and for each reply and edit the time, model, and token or line counts. If you [estimated older usage from git](#estimate-usage-from-before-your-logs), the estimate is uploaded too: for each commit, its id, time, folder and counts. Your messages, Claude's answers and your code are not uploaded.

**The repository must be private.** The dashboard checks this before every upload and uploads nothing if the repository is public or GitHub can't be reached.

A computer uploads when you open or refresh its dashboard. To keep one up to date without opening it, run `python dashboard.py --sync` on a schedule, for example with Task Scheduler or cron.

### How results are combined

- **A session on several computers counts once.** This happens when you copy the `.claude` folder to a new computer, for example. Claude gives every reply and edit its own id, which stays the same in a copy, so the dashboard compares them one by one. It shows a shared reply on the computer where it most likely started. That is a guess, but it never changes the totals.
- **A project on several computers is one project.** Folders match if they have the same Git repository, the same place in your home folder, or the same name. Differences in capitals, spaces and hyphens are ignored. Below the Projects table you can see why folders were matched, separate them, or combine others.
- **Settings are shared.** If two computers have different settings, the newest change wins.
- **Computers never overwrite each other.** Each one writes only its own folder in the repository. Results stay there even if a computer's own history is lost.

## What the numbers mean

**Cost at API prices** is what the same tokens would have cost through Anthropic's API. On a subscription you don't pay this. Prices are in `usage/pricing.json`, with the date they were checked. When a new model comes out, add a line there. The dashboard tells you if a price is missing.

**Lines of code** counts lines Claude added to code files, including edits by helper agents and files written through the shell. Rewriting a line counts again. Scripts in temporary folders are included and also shown separately. Code run directly without saving a file is not counted, and neither are files that Claude's scripts generate.

**Projects** are the folders you opened in Claude. Work in a subfolder counts toward its project. Claude also works in temporary folders, and that counts toward the project its session mostly worked in.

**Type of work** is a guess for each project, based on its name, session titles, file types and the libraries used. Change it in the Projects table if it's wrong.

**Unused plan capacity** is an estimate. Anthropic shows the weekly limit only as a percentage, never in tokens or dollars. The dashboard takes your busiest week as the value of a full week, because your plan allowed at least that much. Two things make it better:

- In **Plan settings**, enter the weekly percentage and reset time from Claude's usage page. If that implies a higher limit, the dashboard uses it.
- If your plan changed, or you know a better figure, set the value of a full week yourself.

The logs don't include Claude chat, cloud sessions or computers you haven't connected, but they all use the same weekly limit. Without a percentage reading for a week, its unused amount is probably too high.

## Why the total may differ from other tools

- Claude logs one reply as several lines while it streams. Adding them all up counts the same tokens repeatedly. This dashboard counts each reply once.
- Some requests, such as conversation summaries, never reach the log. Recent versions of Claude record their own running total, and the dashboard adds the difference. Older sessions don't have that record, so their cost is slightly low.

## Where your data is kept

Your history and settings are in `.claude-usage-dashboard` in your home folder, not in this repository. They are uploaded only if you combine computers, and then only to your own private repository.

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

## Estimate usage from before your logs

If Claude Code already deleted older sessions, the dashboard can estimate them from your git history:

```
python dashboard.py --estimate-from-git
```

It reads every git repository in your home folder (or the folders you name) and keeps your own commits, the ones by git's `user.name` or `user.email`. Then:

1. It finds the commits that sessions still in the logs made, and measures how many tokens one committed line of code took on this computer.
2. It applies that rate to your commits from before the logs, starting from your first Claude Code use. It counts commits with a "Co-Authored-By: Claude" line, and others in repositories where Claude was used.
3. It leaves out copied folders (such as `_legacy` or `resources`), generated files over 3,000 lines, and data files.

The page shows the result as hatched bars, marked as estimates, with a likely range. Use **Include estimates** to turn them off. Plan capacity, sessions and models count logged use only.

Treat it as a rough figure. Work that never ended in a commit is only in the high end of the range. Code you wrote yourself in those repositories counts as Claude's. The estimate is kept in `estimates.json` in the data folder. Run the command again to update it. Time already covered by the dashboard's own records is never estimated.

When you combine computers, each computer uploads its estimate and the combined view adds them all. A commit that several computers estimated counts once. An estimated commit is left out when any computer logged work in the same project within 15 minutes of it, because that work is already counted. Other computers show the estimates once they run this version of the dashboard.

## Tests

```
python -m unittest discover tests
```
