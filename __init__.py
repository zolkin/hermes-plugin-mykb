"""mykb — personal kanban slash command.

/mykb ls                     board snapshot as text + clickable ::preview widget
/mykb show <task-id>         card detail like `hermes kanban show`
/mykb att <task-id> [n|name] print an attachment (1-based index or filename substring)
/mykb help                   usage

Registered with busy_policy="dispatch" so it runs locally while an agent turn is
in flight — no model call, no interruption. Direct CLI fallback:
    python3 ~/.hermes/plugins/mykb/__init__.py ls
"""
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

STATUS_ORDER = ["triage", "todo", "ready", "review", "running", "blocked", "scheduled", "done"]
# Web board link shown in output — set MYKB_WEB (e.g. https://<host>:8444/#/kanban) to enable.
BOARD_WEB = os.environ.get("MYKB_WEB", "").strip()


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))


def _db_path():
    boards = _home() / "kanban" / "boards"
    env = os.environ.get("MYKB_BOARD")
    if env and (boards / env / "kanban.db").is_file():
        return boards / env / "kanban.db"
    cands = sorted(boards.glob("*/kanban.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def _conn():
    db = _db_path()
    if db is None:
        raise RuntimeError("no kanban board db found under %s" % (_home() / "kanban" / "boards"))
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    con.row_factory = sqlite3.Row
    return con


def _fmt_ts(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts if ts and ts > 2e9 else (ts or 0)))
    except Exception:
        return ""


def _load(con):
    tasks = [dict(r) for r in con.execute(
        "select id,title,status,priority,assignee,tenant,created_at,completed_at,result,body "
        "from tasks order by priority desc, created_at desc")]
    atts = {}
    for r in con.execute("select task_id, filename, stored_path from task_attachments order by id"):
        atts.setdefault(r["task_id"], []).append(dict(r))
    order = list(STATUS_ORDER)
    for s in sorted({t["status"] for t in tasks} - set(order)):
        order.insert(order.index("done"), s)
    return tasks, atts, order


def _board_text(tasks, atts, limit_done=6):
    lines = []
    by = {}
    for t in tasks:
        by.setdefault(t["status"], []).append(t)
    counts = " · ".join(f"{len(v)} {s}" for s, v in by.items() if s != "done")
    lines.append(f"KANBAN · {len(tasks)} cards ({counts} · {len(by.get('done', []))} done)")
    icons = {"ready": "🟢", "todo": "⚪", "blocked": "🔴", "running": "🏃", "review": "👀",
             "scheduled": "⏰", "triage": "🧺", "done": "✅"}
    for s in STATUS_ORDER + sorted(set(by) - set(STATUS_ORDER)):
        arr = by.get(s) or []
        if not arr:
            continue
        lines.append(f"\n{icons.get(s, '•')} {s.upper()} ({len(arr)})")
        show = arr if s != "done" else arr[:limit_done]
        for t in show:
            mark = f" · 📄{len(atts[t['id']])}" if t["id"] in atts else ""
            pr = f"p{t['priority']} " if t.get("priority") else ""
            lines.append(f"  /mykb show {t['id']}   {pr}{t['title']}{mark}")
        if s == "done" and len(arr) > limit_done:
            lines.append(f"  … {len(arr) - limit_done} more done")
    if BOARD_WEB:
        lines.append(f"\nweb board: {BOARD_WEB}")
    lines.append("report: /mykb att <task-id> [n|name] · widget: /mykb ls --html")
    return "\n".join(lines)


def _show(con, tid):
    r = con.execute("select * from tasks where id=?", (tid,)).fetchone()
    if r is None:
        return f"mykb: no task {tid}"
    t = dict(r)
    out = [f"{t['id']}: {t['title']}",
           f"  status: {t['status']}  priority: {t.get('priority')}  assignee: {t.get('assignee') or '-'}"]
    body = (t.get("body") or "").replace("\\n", "\n")
    if body:
        out += ["", "Body:", body]
    if t.get("result"):
        out += ["", "Result:", t["result"]]
    cs = con.execute("select author, body, created_at from task_comments where task_id=? order by created_at", (tid,)).fetchall()
    if cs:
        out += ["", f"Comments ({len(cs)}):"]
        for c in cs:
            out += [f"  [{_fmt_ts(c['created_at'])}] {c['author']}: {c['body']}"]
    as_ = con.execute("select filename from task_attachments where task_id=? order by id", (tid,)).fetchall()
    if as_:
        out += ["", "Attachments:"] + [f"  {i+1}. {a['filename']}  (/mykb att {tid} {i+1})" for i, a in enumerate(as_)]
    return "\n".join(out)


def _att(con, tid, sel):
    rows = con.execute("select filename, stored_path from task_attachments where task_id=? order by id", (tid,)).fetchall()
    if not rows:
        return f"mykb: task {tid} has no attachments"
    if not sel:
        return "\n".join([f"Attachments on {tid}:"] + [f"  {i+1}. {a['filename']}  (/mykb att {tid} {i+1})" for i, a in enumerate(rows)])
    pick = None
    if sel.isdigit() and 1 <= int(sel) <= len(rows):
        pick = rows[int(sel) - 1]
    else:
        hits = [a for a in rows if sel.lower() in a["filename"].lower()]
        if len(hits) == 1:
            pick = hits[0]
        elif hits:
            return "multiple matches:\n" + "\n".join(f"  {i+1}. {a['filename']}" for i, a in enumerate(rows) if a in hits)
        else:
            return f"mykb: no attachment matching {sel!r} on {tid}"
    p = Path(pick["stored_path"])
    if not p.is_file():
        return f"mykb: file missing on disk: {p}"
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return f"mykb: cannot read {p.name}: {e}"
    if len(text) > 120000:
        text = text[:120000] + "\n… truncated"
    return f"📄 {tid} · {pick['filename']}\n```\n{text}\n```"


WIDGET = r"""<style>
.kb{font-family:var(--font-family,ui-sans-serif);color:var(--foreground);padding:4px 0}
.kb .stats{font-size:13px;color:var(--muted-foreground);margin:0 0 10px}
.kb .stats a{color:var(--accent);text-decoration:none;margin-left:8px}
.kb .board{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;align-items:start}
.kb .col h3{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted-foreground);margin:0 0 6px}
.kb .card{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:8px 10px;margin-bottom:6px;font-size:13px;cursor:pointer}
.kb .card:hover{border-color:var(--accent)}
.kb .tid{font-size:10px;color:var(--muted-foreground);margin-top:3px}
.kb .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;background:#888}
.kb .rep{font-size:11px;color:var(--accent);border:1px solid var(--border);border-radius:5px;padding:2px 6px;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer}
.kb .rep::before{content:'\1F4C4 '}
.kb .done .card{opacity:.55;font-size:12px}
</style>
<div class="kb"><div class="stats" id="stats"></div><div class="board" id="board"></div></div>
<script>
const DATA=__DATA__, ORDER=__ORDER__, A=__ATT__, WEB=__WEB__;
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e};
const by={};DATA.forEach(t=>{(by[t.status]=by[t.status]||[]).push(t)});
const st=document.getElementById('stats');
st.appendChild(document.createTextNode(`${DATA.length} cards — click a card for /mykb show, a doc for /mykb att (snapshot — rerun /mykb ls to refresh)`));
if(WEB){const a=document.createElement('a');a.href=WEB;a.target='_blank';a.rel='noopener';a.textContent='web board ↗';st.appendChild(a)}
const board=document.getElementById('board');
ORDER.forEach(s=>{const arr=by[s];if(!arr||!arr.length)return;
  if(s==='done')arr.sort((x,y)=>(y.completed_at||0)-(x.completed_at||0));
  const col=el('div','col'+(s==='done'?' done':''));col.appendChild(el('h3',null,`${s} (${arr.length})`));
  arr.forEach(t=>{const c=el('div','card');const row=el('div');const d=el('span','dot');row.appendChild(d);row.appendChild(document.createTextNode(t.title));c.appendChild(row);
  c.appendChild(el('div','tid',t.id+(t.priority?' · p'+t.priority:'')));
  c.setAttribute('data-hermes-send','/mykb show '+t.id);
  (A[t.id]||[]).forEach((f,i)=>{const chip=el('div','rep',f);chip.setAttribute('data-hermes-send','/mykb att '+t.id+' '+(i+1));chip.onclick=e=>{e.stopPropagation();window.hermes&&window.hermes.send&&window.hermes.send('/mykb att '+t.id+' '+(i+1))};c.appendChild(chip)});
  col.appendChild(c)});
  board.appendChild(col)});
</script>"""


def _widget(tasks, atts, order):
    slim = [{"id": t["id"], "title": t["title"], "status": t["status"],
             "priority": t.get("priority"), "completed_at": t.get("completed_at")} for t in tasks]
    names = {tid: [a["filename"] for a in arr] for tid, arr in atts.items()}
    html = (WIDGET.replace("__DATA__", json.dumps(slim))
                  .replace("__ORDER__", json.dumps(order))
                  .replace("__A__", json.dumps(names))
                  .replace("__WEB__", json.dumps(BOARD_WEB)))
    outdir = _home() / "cache" / "scratch"
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / f"mykb-board-{int(time.time())}.html"
    path.write_text(html, encoding="utf-8")
    return str(path)


def _handle(raw_args: str) -> str:
    args = (raw_args or "").split()
    sub = args[0].lower() if args else "ls"
    try:
        con = _conn()
        try:
            if sub in ("help", "-h", "--help"):
                return (__doc__ or "").strip()
            if sub == "ls":
                tasks, atts, order = _load(con)
                if "--html" in args[1:]:
                    p = _widget(tasks, atts, order)
                    return f'::preview{{file="{p}"}}'
                p = _widget(tasks, atts, order)
                return _board_text(tasks, atts) + f'\n::preview{{file="{p}"}}'
            if len(args) < 2:
                return "usage: /mykb ls | show <task-id> | att <task-id> [n|name]"
            if sub == "show":
                return _show(con, args[1])
            if sub == "att":
                return _att(con, args[1], args[2] if len(args) > 2 else "")
            return f"mykb: unknown subcommand {sub!r} (try: ls, show, att, help)"
        finally:
            con.close()
    except Exception as e:  # never crash the dispatch loop
        return f"mykb: error: {e}"


def register(ctx) -> None:
    ctx.register_command(
        "mykb",
        handler=_handle,
        description="Personal kanban: /mykb ls (board), /mykb show <id>, /mykb att <id> [n].",
        args_hint="[ls | show <id> | att <id> [n|name]]",
        busy_policy="dispatch",
    )


if __name__ == "__main__":
    print(_handle(" ".join(sys.argv[1:])))
