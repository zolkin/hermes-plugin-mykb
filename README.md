# hermes-plugin-mykb

A personal kanban reader as a [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin slash command. It reads the local Hermes kanban board (`~/.hermes/kanban/boards/<slug>/kanban.db`) **directly in the chat process** — registered with `busy_policy="dispatch"`, so it runs even while an agent turn is in flight: no model call, no interruption of the agent's work.

## Install

```bash
hermes plugins install zolkin/hermes-plugin-mykb
hermes plugins enable mykb
```

The running gateway hot-reloads plugins; `/mykb ls` should work immediately.

## Usage

| Command | What it does |
|---|---|
| `/mykb ls` | Board snapshot grouped by status (priorities, attachment counts) + the widget: inline `::preview` on the desktop app, a served-page link on PWA/mobile (see `/widget` below) |
| `/mykb ls --html` | Widget only (same surface logic) |
| `/mykb show <task-id>` | Card detail: status, body, result, comments, attachment list |
| `/mykb att <task-id> [n\|name]` | Print an attachment (1-based index or filename substring) |
| `/mykb help` | Usage |

The widget is **self-rendering**: card details (result, body, comments, event log, parent/child links) and the full text of every attachment (<200 KB each) are embedded in the snapshot when it is built, so expanding a card or reading a report is pure client-side — no further commands, no agent turn.

## HTTP route

The plugin ships a backend mounted at `/api/plugins/mykb/` (gateway session-auth, like the rest of the webapp API):

- `GET /api/plugins/mykb/widget` — regenerates and serves the widget as a standalone dark-themed page. This is what non-desktop surfaces link to, since the `::preview` directive only renders inside the desktop chat frame.
  - **Hash deep-links**: appending `#<task-id>` opens the page with that card already expanded and scrolled into view (`…/widget#t_d7450b1a`). On non-desktop surfaces the board listing uses this: every `/mykb show <id>` token is a markdown link to its deep-link, so tapping a card in the text output shows the card — no chat-message postMessage/bubble machinery involved.

## Configuration

Environment variables (e.g. in `~/.hermes/.env`):

| Var | Purpose |
|---|---|
| `MYKB_WEB` | Your webapp origin used two ways: the "web board ↗" link appended to `/mykb ls` (e.g. `https://<host>:8444/#/kanban`) and, on non-desktop surfaces, the served-widget URL derived from it (`https://<host>:8444/api/plugins/mykb/widget`). Widget features degrade gracefully when unset. |
| `MYKB_BOARD` | Board slug when you have more than one board under `~/.hermes/kanban/boards/`. Default: most recently active. |


## How it works

- Read-only SQLite access (`mode=ro`) to the board DB: `tasks`, `task_comments`, `task_events`, `task_links`, `task_attachments` (+ attachment files under `attachments/`).
- `ctx.register_command("mykb", ..., busy_policy="dispatch")` — the classic Hermes contract for plugin slash commands that answer locally instead of becoming a model turn.
- Handlers must return promptly; everything here is a few indexed queries.
- CLI fallback (also handy in scripts): `python3 ~/.hermes/plugins/mykb/__init__.py ls`

## Notes

- The widget follows Hermes' `::preview{file=...}` convention and uses the host app's injected theme vars only.
- Written for one user's board; no auth, no network, no writes — if you can read the DB file, you can run it.

## License

MIT — see [LICENSE](LICENSE).

---

*Built with automation by zolkin's Hermes agent; reviewed by a human.*
