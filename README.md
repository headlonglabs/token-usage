# Token usage

A local dashboard of daily tokens and current limits for Claude Code, Codex and Antigravity on this computer.

![The dashboard, with limits for each tool on the left and daily tokens by model on the right](docs/dashboard.png)

*Sample numbers.*

Open http://127.0.0.1:5480/. `Install-Tasks.ps1` adds three scheduled tasks for the current user, in the Task Scheduler folder `HeadlongLabs` (`-Remove` deletes them):

- **Token usage server** starts the site at login.
- **Token usage daily scan** saves new usage at 9:00 AM, or as soon as possible afterward if the laptop was off or asleep.
- **Token usage popup** waits for Ctrl+Alt+Y, starting at login.

**Ctrl+Alt+Y** shows the 5-hour and weekly limits over any app, with the projected use at reset. Antigravity's limits for Claude models are only on the dashboard. Esc or the same key closes it. It reads from the server, and asks for a rescan if the last check is over 5 minutes old. To use another key, change `KEY` in `popup.py` and restart the popup task.

To run the server by hand: `python server.py`. After changing `server.py` or `collector.py`, restart the server task.

The server also rescans every hour on the hour while it runs, so the weekly limits are read often enough to split by day.

The page rescans every 10 minutes while it's open, when it opens if the last check is over 5 minutes old, or when you press Refresh. Needs Python 3.12 or later, no packages.

## Where the numbers come from

| Tool | Tokens | Limits |
|---|---|---|
| Claude Code | `~\.claude\projects\**\*.jsonl`, subagents included, each reply counted once | `claude -p /usage` (uses no tokens) |
| Codex | `~\.codex\sessions` and `archived_sessions` | last reading saved in those logs |
| Antigravity | `~\.gemini\antigravity*\conversations\*.db` | `agy usage --json` |

- Days are in this computer's time zone.
- `data\history.json` keeps every day found so far, and a rescan never lowers a past day. Claude Code deletes transcripts after about 30 days, so this file becomes the only record of older days. The daily scan keeps it current.
- The tools don't report weekly limit use by day. `week_by_day()` works it out from saved readings (the `weekly` part of `history.json`): the rise between two readings on one day is measured, and a rise across several days is shared out by token use on this computer and marked `~`. Limits cover the whole account, so chats and other computers can make an estimate wrong.
- Claude app chats, cloud sessions and other computers are not in the token totals.
- The projection for each limit is percent used divided by the share of its 5 hours or 7 days that has passed. It waits for the first 1/7 (43 minutes or a day), and warns above 100%.

`static\roboto-flex.woff2` is Roboto Flex (Latin characters) from Google Fonts, under the SIL Open Font License (`static\roboto-flex-OFL.txt`).

This project isn't affiliated with Anthropic, OpenAI or Google. The tool icons are simple redrawings that identify each product; the names and logos belong to their owners.

Tests: `python tests\test_collector.py` and `python tests\test_popup.py`

License: [MIT](LICENSE), except the bundled font.
