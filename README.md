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
| `/mykb ls` | Board snapshot grouped by status (priorities, attachment counts) + an inline clickable widget (`::preview`) on surfaces that render it |
| `/mykb ls --html` | Widget only |
| `/mykb show <task-id>` | Card detail: status, body, result, comments, attachment list |
| `/mykb att <task-id> [n\|name]` | Print an attachment (1-based index or filename substring) |
| `/mykb help` | Usage |

In the widget, clicking a card sends `/mykb show <id>` and clicking a 📄 chip sends `/mykb att <id> <n>` — board browsing never leaves the chat.

## Configuration

Environment variables (e.g. in `~/.hermes/.env`):

| Var | Purpose |
|---|---|
| `MYKB_WEB` | Web board link appended to `/mykb ls` (e.g. `https://<your-gateway-host>:8444/#/kanban`). Omitted when unset. |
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
