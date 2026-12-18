"""mykb — personal kanban slash command.

/mykb ls                     board snapshot as text + clickable ::preview widget
/mykb ls --html              widget only
/mykb show <task-id>         card detail like `hermes kanban show`
/mykb att <task-id> [n|name] print an attachment (1-based index or filename substring)
/mykb help                   usage

The widget is SELF-RENDERING: card detail (body/result/comments/events/links) and the full
text of attachments are embedded in the snapshot at build time, so expanding a card or
reading a report is pure client-side — no agent turn, no network, no auth.

Registered with busy_policy="dispatch" so it runs locally while an agent turn is
in flight — no model call, no interruption. Composer arg tooltips complete live task ids
for show/att (runtime _DYNAMIC_COMPLETIONS entry, needs a gateway restart to (re)register).
Direct CLI fallback:
    python3 ~/.hermes/plugins/mykb/__init__.py ls
"""
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

STATUS_ORDER = ["triage", "todo", "ready", "review", "running", "blocked", "scheduled", "done"]
# Web board link shown in output — set MYKB_WEB (e.g. https://<host>:8444/#/kanban) to enable.
BOARD_WEB = os.environ.get("MYKB_WEB", "").strip()
ATT_EMBED_MAX = 200_000


def _j(obj) -> str:
    """json.dumps hardened for <script> embedding: '</' cannot terminate a script tag once
    the slash is escaped, and '<\\u0021--' neutralizes HTML-comment sequences. Values are
    unchanged when JS parses the literals, so textContent renders the original text."""
    return json.dumps(obj).replace("</", "<\\/").replace("<!--", "<\\u0021--")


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
    files = {}
    for a in con.execute("select task_id, filename, stored_path from task_attachments order by id"):
        p = Path(a["stored_path"])
        txt = ""
        try:
            if p.is_file() and p.stat().st_size < ATT_EMBED_MAX:
                txt = p.read_text(encoding="utf-8", errors="replace")
            else:
                txt = "(not embedded — use /mykb att)"
        except Exception:
            txt = "(unreadable — use /mykb att)"
        files.setdefault(a["task_id"], []).append({"f": a["filename"], "t": txt})
    order = list(STATUS_ORDER)
    for s in sorted({t["status"] for t in tasks} - set(order)):
        order.insert(order.index("done"), s)
    return tasks, files, order


def _detail(con, tasks, files):
    det = {}
    for t in tasks:
        tid = t["id"]
        r = con.execute("select body, result, assignee from tasks where id=?", (tid,)).fetchone()
        det[tid] = {
            "body": ((r["body"] or "") if r else "").replace("\\n", "\n"),
            "result": (r["result"] or "") if r else "",
            "assignee": (r["assignee"] or "") if r else "",
            "comments": [{"a": c["author"], "ts": c["created_at"], "b": c["body"]} for c in con.execute(
                "select author, body, created_at from task_comments where task_id=? order by created_at", (tid,))],
            "events": [{"k": e["kind"], "ts": e["created_at"], "p": str(e["payload"])[:200]} for e in con.execute(
                "select kind, payload, created_at from task_events where task_id=? order by id desc limit 8", (tid,))][::-1],
            "parents": [x["parent_id"] for x in con.execute(
                "select parent_id from task_links where child_id=?", (tid,))],
            "children": [x["child_id"] for x in con.execute(
                "select child_id from task_links where parent_id=?", (tid,))],
            "files": files.get(tid, []),
        }
    return det


def _board_text(tasks, files, limit_done=6):
    # Card refs are BARE [task-id] tokens: typing `/mykb show ` then the id gets live composer
    # tooltips (all cards, filters as you type), so the listing only needs the id. Markdown links
    # were tried (v1.3) and removed — command-panel output is plain text, the link syntax only
    # survives copy+paste as noise.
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
            mark = f" · 📄{len(files[t['id']])}" if t["id"] in files else ""
            pr = f"p{t['priority']} " if t.get("priority") else ""
            lines.append(f"  [{t['id']}]   {pr}{t['title']}{mark}")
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


# Template rules (learned the hard way, keep them): raw string so JS escapes reach JS intact;
# data via json.dumps token substitution only (never %-format — CSS %-sequences crash it); file
# content rendered strictly via createElement/textContent (no innerHTML for bodies); ONE
# module-scope openId so exactly one card is expanded; unknown statuses auto-inserted before
# 'done' or those cards vanish; no lone \udXXX escapes — emoji via CSS content:'\1F4C4'.
WIDGET = r"""<style>
.kb{font-family:var(--font-family,ui-sans-serif);color:var(--foreground,#e8e8ee);padding:4px 0}
.kb .stats{font-size:13px;color:var(--muted-foreground,#9a9aa8);margin:0 0 10px}
.kb .stats a{color:var(--accent,#7aa2f7);text-decoration:none;margin-left:8px}
.kb .legend{display:flex;gap:12px;flex-wrap:wrap;font-size:11px;color:var(--muted-foreground,#9a9aa8);margin-bottom:10px}
.kb .dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px}
.kb .board{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;align-items:start}
.kb .col h3{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted-foreground,#9a9aa8);margin:0 0 6px}
.kb .card{background:var(--card,#1b1b22);border:1px solid var(--border,#3a3a44);border-radius:8px;padding:8px 10px;margin-bottom:6px;font-size:13px;cursor:pointer}
.kb .card:hover{border-color:var(--accent,#7aa2f7)}
.kb .card .tid{font-size:10px;color:var(--muted-foreground,#9a9aa8);margin-top:3px}
.kb .chip{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px}
.kb .reps{margin-top:5px;display:flex;flex-direction:column;gap:3px}
.kb .rep{font-size:11px;color:var(--accent,#7aa2f7);border:1px solid var(--border,#3a3a44);border-radius:5px;padding:2px 6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer}
.kb .rep::before{content:'\1F4C4 '}
.kb .done .card{opacity:.6;font-size:12px}
.kb .detail{margin-top:6px;font-size:12px;border-top:1px dashed var(--border,#3a3a44);padding-top:6px}
.kb .detail .meta{color:var(--muted-foreground,#9a9aa8);font-size:11px;margin-bottom:4px}
.kb .detail .body,.kb .detail .cmt{white-space:pre-wrap;word-break:break-word;margin:4px 0;line-height:1.45}
.kb .detail .cmt{border-left:2px solid var(--border,#3a3a44);padding-left:8px}
.kb .detail .who{font-size:10px;color:var(--muted-foreground,#9a9aa8)}
.kb .file{background:var(--card,#1b1b22);border:1px solid var(--border,#3a3a44);border-radius:6px;padding:8px;max-height:420px;overflow:auto;margin-top:6px}
.kb .file h1,.kb .file h2,.kb .file h3{font-size:13px;margin:8px 0 4px}
.kb .file pre{margin:4px 0;white-space:pre-wrap;word-break:break-word}
.kb .ev{font-size:10px;color:var(--muted-foreground,#9a9aa8);font-family:monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kb .showall{font-size:11px;color:var(--muted-foreground,#9a9aa8);margin-top:4px;cursor:pointer;text-decoration:underline}
</style>
<div class="kb"><div class="stats" id="stats"></div><div class="legend" id="legend"></div><div class="board" id="board"></div></div>
<script>
const DATA=__DATA__, PALETTE=__PALETTE__, ORDER=__ORDER__, DET=__DET__, WEB=__WEB__;
const el=(t,c,tx)=>{const e=document.createElement(t);if(c)e.className=c;if(tx!=null)e.textContent=tx;return e};
function fmtTs(ts){try{return new Date(ts<1e12?ts*1000:ts).toISOString().slice(0,16).replace('T',' ')}catch(e){return ts}}
function renderMd(box,txt){
  const lines=txt.split('\n');let inCode=false,pre=null;
  for(const ln of lines){
    if(ln.trim().startsWith('```')){if(inCode){pre=null;inCode=false}else{pre=el('pre');box.appendChild(pre);inCode=true}continue}
    if(inCode&&pre){pre.textContent+=ln+'\n';continue}
    let m;
    if(m=ln.match(/^(#{1,4})\s+(.*)/)){box.appendChild(el('h'+Math.min(m[1].length+1,4),null,m[2]));continue}
    if(m=ln.match(/^\s*[-*]\s+(.*)/)){box.appendChild(el('li',null,m[1]));continue}
    if(m=ln.match(/^\s*(\d+)\.\s+(.*)/)){box.appendChild(el('li',null,m[1]+'. '+m[2]));continue}
    const p=el('pre',null,ln||'\u00A0');p.style.margin='2px 0';p.style.whiteSpace='pre-wrap';box.appendChild(p);
  }
}
function buildDetail(card,t){
  const d=DET[t.id];if(!d)return;
  const box=el('div','detail');
  box.appendChild(el('div','meta',t.status+(t.priority?' \u00b7 p'+t.priority:'')+(d.assignee?' \u00b7 '+d.assignee:'')));
  if(d.result){const r=el('div','body');r.appendChild(el('b',null,'Result: '));r.appendChild(document.createTextNode(d.result));box.appendChild(r)}
  if(d.body){box.appendChild(el('div','body',d.body))}
  if(d.parents.length||d.children.length)box.appendChild(el('div','meta',(d.parents.length?'parents: '+d.parents.join(', '):'')+(d.parents.length&&d.children.length?' \u00b7 ':'')+(d.children.length?'children: '+d.children.join(', '):'')));
  for(const c of d.comments){const cm=el('div','cmt');cm.appendChild(el('div','who',c.a+' \u00b7 '+fmtTs(c.ts)));cm.appendChild(el('div',null,c.b));box.appendChild(cm)}
  const evWrap=el('div');
  const evLine=e=>el('div','ev',fmtTs(e.ts)+' '+e.k+' '+e.p);
  d.events.slice(-4).forEach(e=>evWrap.appendChild(evLine(e)));
  if(d.events.length>4){const sa=el('div','showall','show '+d.events.length+' events');let open=false;sa.onclick=ev=>{ev.stopPropagation();evWrap.innerHTML='';(open?d.events.slice(-4):d.events).forEach(e=>evWrap.appendChild(evLine(e)));sa.textContent=open?('show '+d.events.length+' events'):'fewer events';open=!open}}
  box.appendChild(evWrap);
  box.onclick=ev=>ev.stopPropagation();
  card.appendChild(box);
}
function openFile(card,t,i){
  // SINGLE functional chip set (on the card itself). The old design ALSO drew a duplicate
  // chip row inside the detail and left the card-level row decorative: clicking a specific
  // file just toggled the card, so the nearest WORKING control was the detail's first chip
  // -> "always opens the first one" (owner report 2026-12-18). Decorative duplicates are banned.
  if(!card.querySelector('.detail')){
    board.querySelectorAll('.detail').forEach(d=>d.remove());
    openId=t.id;buildDetail(card,t);
  }
  const box=card.querySelector('.detail');if(!box)return;
  const old=box.querySelector('.file[data-i="'+i+'"]');if(old){old.remove();return}
  const f=((DET[t.id]||{}).files||[])[i];if(!f)return;
  const v=el('div','file');v.dataset.i=i;
  if(/\.(md|markdown)$/i.test(f.f))renderMd(v,f.t);else v.appendChild(el('pre',null,f.t||'(empty or binary)'));
  box.appendChild(v);v.scrollIntoView({block:'nearest'});
}
const byStatus={};DATA.forEach(t=>{(byStatus[t.status]=byStatus[t.status]||[]).push(t)});
const doneC=(byStatus.done||[]).sort((a,b)=>(b.completed_at||0)-(a.completed_at||0));
const st=document.getElementById('stats');
st.appendChild(document.createTextNode(`${DATA.length} cards \u2014 ${(byStatus.ready||[]).length} ready \u00b7 ${(byStatus.done||[]).length} done \u00b7 ${(byStatus.blocked||[]).length} blocked \u2014 click a card to expand, a doc to read (snapshot; /mykb ls refreshes)`));
if(WEB){const a=document.createElement('a');a.href=WEB;a.target='_blank';a.rel='noopener';a.textContent='web board \u2197';st.appendChild(a)}
const tenants=[...new Set(DATA.map(t=>t.tenant||''))];
const lg=document.getElementById('legend');
tenants.forEach(x=>{const s=el('span');const d=el('span','dot');d.style.background=(Object.hasOwn(PALETTE,x)&&PALETTE[x]?PALETTE[x]:'#888');s.appendChild(d);s.appendChild(document.createTextNode(x||'\u2014'));lg.appendChild(s)});
const board=document.getElementById('board');
let openId=null;
ORDER.forEach(s=>{
  const arr=(s==='done'?doneC:(byStatus[s]||[]).slice().sort((x,y)=>(y.priority||0)-(x.priority||0)));
  if(!arr.length)return;
  const col=el('div','col'+(s==='done'?' done':''));
  col.appendChild(el('h3',null,`${s} (${arr.length})`));
  arr.forEach(t=>{
    const card=el('div','card');card.dataset.id=t.id;
    const row=el('div');const chip=el('span','chip');chip.style.background=(Object.hasOwn(PALETTE,t.tenant||'')&&PALETTE[t.tenant||'']?PALETTE[t.tenant||'']:'#888');row.appendChild(chip);row.appendChild(document.createTextNode(t.title));card.appendChild(row);
    card.appendChild(el('div','tid',t.id+(t.priority?' \u00b7 p'+t.priority:'')));
    const names=(DET[t.id]&&DET[t.id].files||[]).map(f=>f.f);
    if(names.length){const rp=el('div','reps');names.forEach((n,i)=>{const ch=el('div','rep',n);ch.onclick=ev=>{ev.stopPropagation();openFile(card,t,i)};rp.appendChild(ch)});card.appendChild(rp)}
    card.onclick=()=>{
      board.querySelectorAll('.detail').forEach(d=>d.remove());
      const was=(openId===t.id); openId=null;
      if(was)return;
      openId=t.id; buildDetail(card,t);
    };
    col.appendChild(card);
  });
  board.appendChild(col);
});
function hashNav(){
  const id=(location.hash||'').slice(1);
  if(!id||!DATA.some(t=>t.id===id))return;   // strict membership gate — the real protection
  // charset filter below is redundant after that gate; keep both — do NOT "simplify" the gate away
  const sel='.card[data-id="'+id.replace(/[^A-Za-z0-9_\-]/g,'')+'"]';
  const c=board.querySelector(sel);
  if(!c)return;
  board.querySelectorAll('.detail').forEach(d=>d.remove());openId=null;
  c.scrollIntoView({block:'center'});c.click();
}
hashNav();
window.addEventListener('hashchange',hashNav);
</script>"""


def _widget_html(tasks, files, order, det, standalone=False):
    slim = [{"id": t["id"], "title": t["title"], "status": t["status"], "tenant": t.get("tenant") or "",
             "priority": t.get("priority"), "completed_at": t.get("completed_at")} for t in tasks]
    palette = {"turnstone": "#e0a458", "hermes": "#7aa2f7", "model": "#9ece6a", "obs": "#bb9af7",
               "team": "#f7768e", "": ""}
    # ONE re.sub pass with a callable: sequential str.replace chains would let board data
    # containing a later placeholder token (e.g. a card titled "__DET__") get substituted
    # again into the embedded JS; re.sub with a function never re-scans substituted text.
    payloads = {"DATA": _j(slim), "PALETTE": _j(palette), "ORDER": _j(order),
                "DET": _j(det), "WEB": _j(_safe_web())}
    html = re.sub(r"__(DATA|PALETTE|ORDER|DET|WEB)__", lambda mm: payloads[mm.group(1)], WIDGET)
    if standalone:
        html = ("<!doctype html><html><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>mykb board</title>"
                "<style>html,body{margin:0;background:#111116;color:#e8e8ee}"
                "body{padding:14px;font-family:ui-sans-serif,system-ui}</style>"
                "</head><body>" + html + "</body></html>")
    return html


def _widget(tasks, files, order, det, standalone=False):
    html = _widget_html(tasks, files, order, det, standalone=standalone)
    outdir = _home() / "cache" / "scratch"
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / f"mykb-board-{int(time.time())}.html"
    path.write_text(html, encoding="utf-8")
    return str(path)


def _safe_web():
    """Owner-configured board link, accepted only with an http(s) scheme (defense-in-depth
    against a javascript:/data: value landing in an <a href>)."""
    w = BOARD_WEB
    return w if w.startswith(("http://", "https://")) else ""


def _widget_url():
    """Served-widget URL on the gateway origin (derived from MYKB_WEB), for surfaces that
    cannot render the desktop-only ::preview directive (PWA/mobile/CLI)."""
    w = _safe_web()
    if not w:
        return ""
    try:
        from urllib.parse import urlsplit
        s = urlsplit(w)
        if s.scheme in ("http", "https") and s.netloc:
            base = s.path.rstrip("/")  # keep a subpath prefix if the gateway is hosted under one
            return "%s://%s%s/api/plugins/mykb/widget" % (s.scheme, s.netloc, base)
    except Exception:
        pass
    return ""


def _handle(raw_args: str, platform: str = "") -> str:
    args = (raw_args or "").split()
    sub = args[0].lower() if args else "ls"
    try:
        con = _conn()
        try:
            if sub in ("help", "-h", "--help"):
                return (__doc__ or "").strip()
            if sub == "ls":
                tasks, files, order = _load(con)
                html_only = "--html" in args[1:]
                # ::preview renders ONLY in the desktop chat frame; other surfaces (PWA/mobile,
                # CLI) get the served-widget link when MYKB_WEB is set, else plain text.
                url = _widget_url()
                if platform == "desktop":
                    p = _widget(tasks, files, order, _detail(con, tasks, files))
                    widget_line = f'::preview{{file="{p}"}}'
                elif url:
                    widget_line = "board widget: " + url
                else:
                    widget_line = ""
                if html_only:
                    return widget_line or "mykb: no widget for this surface (set MYKB_WEB for a served page)"
                extra = widget_line or "widget: desktop app only, or set MYKB_WEB for a served page"
                return _board_text(tasks, files) + "\n" + extra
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


_COMPL_TTL = 5.0
_compl_cache = {"ts": 0.0, "ids": []}


def _task_options():
    """Live (id, status·title) rows for composer completion; done cards last. TTL-cached —
    the completer fires per keystroke (same pattern as upstream's memoised /personality list)."""
    now = time.time()
    if now - _compl_cache["ts"] > _COMPL_TTL:
        con = _conn()
        try:
            _compl_cache["ids"] = [(r["id"], "%s \u00b7 %s" % (r["status"], (r["title"] or "")[:56]))
                                   for r in con.execute(
                "select id,title,status from tasks "
                "order by (completed_at is not null), priority desc, created_at desc")]
        finally:
            con.close()
        _compl_cache["ts"] = now
    return _compl_cache["ids"]


_SUBS = (("ls", "board snapshot"), ("show", "card detail <task-id>"),
         ("att", "attachment <task-id> [n|name]"), ("help", "usage"))


def _mykb_completions(sub_text: str, _partial):
    """Composer arg tooltips for /mykb: subcommand -> live task ids -> attachment picks.
    Yields prompt_toolkit Completions replacing the word under the cursor (the same shape the
    built-in /personality handler yields, so desktop + TUI + CLI all render it).
    MUST NEVER RAISE: commands_completion yields handlers from without containment (upstream's
    own handlers are @_quiet-wrapped) — so candidates are MATERIALIZED inside a try, and only
    the pure Completion construction happens outside. Containment cost: a DB hiccup shows no
    tooltips, nothing else (review BLOCK finding 1, 2026-12-18)."""
    try:
        from prompt_toolkit.completion import Completion
        parts = sub_text.split()
        trailing = sub_text.endswith(" ")
        word = "" if (trailing or not parts) else parts[-1]
        low = word.lower()

        def cands():
            if not parts or (len(parts) == 1 and not trailing):
                for s, meta in _SUBS:
                    if s.startswith(low):
                        yield s, meta
                return
            cmd = parts[0].lower()
            if cmd not in ("show", "att"):
                return
            if len(parts) <= 2 and not (cmd == "att" and len(parts) == 2 and trailing):
                if len(parts) == 2 and cmd == "show" and trailing:  # id complete + space: nothing after
                    return
                for tid, meta in _task_options():
                    if tid.lower().startswith(low):
                        yield tid, meta
                return
            if cmd == "att" and (len(parts) == 3 and not trailing):
                tid = parts[1]
            elif cmd == "att" and len(parts) == 2 and trailing:
                tid = parts[1]
            else:
                return
            con = _conn()
            try:
                rows = con.execute("select filename from task_attachments where task_id=? order by id",
                                   (tid,)).fetchall()
            finally:
                con.close()
            for i, r in enumerate(rows):
                name = (r["filename"] or "").lower()
                if str(i + 1).startswith(low) or name.startswith(low):
                    # insert the 1-based index (filenames may contain spaces and would split() in
                    # _handle); the tooltip meta shows which file that number picks
                    yield str(i + 1), r["filename"]

        out = [(text, meta) for text, meta in cands() if text != low]
    except Exception:
        return
    for text, meta in out:
        yield Completion(text, start_position=-len(word), display=text, display_meta=meta)


def _register_completions() -> None:
    """Surface /mykb arg tooltips in the composer. Upstream has NO plugin-facing completion API;
    `complete.slash` -> SlashCommandCompleter reads the module-level _DYNAMIC_COMPLETIONS dict at
    completion time, so a guarded runtime entry is the only seam. Fails soft on any upstream
    refactor: worst case the tooltips vanish, the command itself keeps working."""
    try:
        from hermes_cli import commands_completion as cc
        if isinstance(getattr(cc, "_DYNAMIC_COMPLETIONS", None), dict):
            cc._DYNAMIC_COMPLETIONS["/mykb"] = (_mykb_completions, False)
    except Exception:
        pass


def register(ctx) -> None:
    ctx.register_command(
        "mykb",
        handler=_handle,
        description="Personal kanban: /mykb ls (board + widget), /mykb show <id>, /mykb att <id> [n].",
        args_hint="[ls | show <id> | att <id> [n|name]]",
        busy_policy="dispatch",
    )
    _register_completions()


if __name__ == "__main__":
    print(_handle(" ".join(sys.argv[1:])))
