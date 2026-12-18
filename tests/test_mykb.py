#!/usr/bin/env python3
"""Tests for the mykb plugin — run: python3 tests/test_mykb.py (no deps, plain asserts).

Covers the two owner-reported bug classes plus the security invariants:
  1. MULTIPLE ATTACHMENTS: `/mykb att <id> <n|name>` must pick THAT file, not the first;
     the widget must give every file chip a working, per-index open (guard: template shape).
  2. LISTING FORMAT: board rows carry bare [task-id] tokens — no /mykb show prefix, no
     markdown links (command panel is plain text; owner copy-pastes the text).
  3. COMPLETIONS: subcommand -> live task ids -> attachment-index stages; guarded
     _DYNAMIC_COMPLETIONS registration fails soft.
  4. SCRIPT-EMBED SECURITY: </script> breakout neutralised; placeholder tokens inside
     card data are not re-substituted (one re.sub pass).
"""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
spec = importlib.util.spec_from_file_location("mykb", HERE.parent / "__init__.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

# ---------------------------------------------------------------- fixtures

TMP = Path(tempfile.mkdtemp(prefix="mykb-test-"))
FILES = {}
for name, body in [("a.sh", "#!/bin/sh\necho ALPHA-ONE\n"),
                   ("B report.md", "# BRAVO-DOC\n\nbody two\n"),
                   ("c.log", "2026-01-01T00:00:00Z CHARLIE-THREE\n")]:
    p = TMP / name
    p.write_text(body)
    FILES[name] = body

DB = TMP / "kanban.db"
con = sqlite3.connect(DB)
con.executescript("""
create table tasks(id text primary key, title text, status text, priority int,
                   assignee text, tenant text, created_at int, completed_at int,
                   result text, body text);
create table task_attachments(id integer primary key, task_id text, filename text, stored_path text);
create table task_comments(id integer primary key, task_id text, author text, body text, created_at int);
create table task_events(id integer primary key, task_id text, kind text, payload text, created_at int);
create table task_links(id integer primary key, parent_id text, child_id text);
""")
con.execute("insert into tasks values('t_aaa','First card','ready',5,'','turnstone',100,NULL,'','body')"
            .replace("'body'", "'has \\\\n newline'"))
con.execute("insert into tasks values('t_bbb','Done card','done',1,'','',101,199,'ok','')")
con.execute("insert into tasks values('t_inj','</script><img src=x onerror=\"window.__xss=1\"> evil __DET__','todo',3,'','',102,NULL,'','')")
for i, name in enumerate(["a.sh", "B report.md", "c.log"]):
    con.execute("insert into task_attachments(task_id,filename,stored_path) values('t_aaa',?,?)",
                (name, str(TMP / name)))
con.execute("insert into task_attachments(task_id,filename,stored_path) values('t_bbb',?,?)",
            ("solo.md", str(FILES and TMP / "B report.md")))
con.commit()
con.row_factory = sqlite3.Row


def fresh():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


# keep the module under test pointed at the fixture board
m._conn = fresh

# ---------------------------------------------------------------- 1. att selection

def t_att_index_picks_that_file():
    c = fresh()
    for n, marker in [(1, "ALPHA-ONE"), (2, "BRAVO-DOC"), (3, "CHARLIE-THREE")]:
        out = m._att(c, "t_aaa", str(n))
        assert marker in out, f"att {n} must contain {marker}, got: {out[:120]}"
    assert "ALPHA" not in m._att(c, "t_aaa", "2"), "index 2 must not leak file 1"
    assert "CHARLIE" not in m._att(c, "t_aaa", "1"), "index 1 must not leak file 3"


def t_att_name_substring_and_errors():
    c = fresh()
    assert "BRAVO-DOC" in m._att(c, "t_aaa", "report.md")      # case-insensitive substring
    assert "ALPHA-ONE" in m._att(c, "t_aaa", "a.sh")
    multi = m._att(c, "t_aaa", ".")                            # matches all three
    assert multi.startswith("multiple matches:") and "c.log" in multi
    assert "no attachment matching" in m._att(c, "t_aaa", "zzz")
    assert "no attachments" in m._att(c, "t_inj", "1")
    listing = m._att(c, "t_aaa", "")
    assert listing.count(". ") >= 3 and "a.sh" in listing and "c.log" in listing


# ---------------------------------------------------------------- 2. listing format

def t_board_text_bare_ids_no_links():
    c = fresh()
    tasks, files, _ = m._load(c)
    out = m._board_text(tasks, files)
    assert "[t_aaa]" in out, "ids render as bare [task-id] brackets"
    assert "/mykb show t_" not in out, "no /mykb show prefix in listing rows"
    assert "](" not in out, "no markdown links anywhere"
    assert "[/mykb" not in out
    assert "KANBAN · 3 cards" in out


# ---------------------------------------------------------------- 3. completions

def t_completions_stages():
    comps = types.ModuleType("prompt_toolkit.completion")

    class Completion:  # shape-compatible stand-in
        def __init__(self, text, start_position=0, display=None, display_meta=None):
            self.text, self.start_position = text, start_position
            self.display, self.display_meta = display, display_meta

    comps.Completion = Completion
    pt = types.ModuleType("prompt_toolkit")
    pt.completion = comps
    saved = dict(sys.modules)
    sys.modules["prompt_toolkit"] = pt
    sys.modules["prompt_toolkit.completion"] = comps
    try:
        got = lambda text: [(c.text, c.display_meta, c.start_position)
                            for c in m._mykb_completions(text, text)]
        subs = [t for t, _, _ in got("")]
        assert subs == ["ls", "show", "att", "help"], subs
        assert [t for t, _, _ in got("sh")] == ["show"]
        ids = [t for t, _, _ in got("show t_")]
        assert set(ids) == {"t_aaa", "t_bbb", "t_inj"}          # ALL cards, unfiltered prefix
        assert "t_aaa" in [t for t, _, _ in got("show t_a")]    # filters down as you type
        assert [t for t, _, _ in got("show t_aaa")] == []       # exact word already typed
        picks = got("att t_aaa ")
        assert [t for t, _, _ in picks] == ["1", "2", "3"]
        assert picks[0][1] == "a.sh" and picks[1][1] == "B report.md"  # meta names the file
        # partial index: "2" equals the only candidate word -> exact-word skip, nothing offered
        assert [t for t, _, _ in got("att t_aaa 2")] == []
        assert [t for t, _, _ in got("help ")] == []
    finally:
        sys.modules.clear()
        sys.modules.update(saved)


def t_completions_never_raise():
    # ship-review BLOCK finding (2026-12-18): commands_completion yields handlers WITHOUT
    # containment — a DB error escaping the generator would produce per-keystroke RPC errors.
    import types as _t
    comps = _t.ModuleType("prompt_toolkit.completion")

    class Completion:
        def __init__(self, text, start_position=0, display=None, display_meta=None):
            self.text, self.start_position = text, start_position

    comps.Completion = Completion
    pt = _t.ModuleType("prompt_toolkit"); pt.completion = comps
    saved = dict(sys.modules)
    sys.modules["prompt_toolkit"] = pt
    sys.modules["prompt_toolkit.completion"] = comps
    good = m._conn

    def boom():
        raise RuntimeError("no kanban board db found")
    try:
        for stage in ("", "show t_", "att t_aaa ", "att t_aaa 2"):
            m._conn = boom
            m._compl_cache.update(ts=0.0, ids=[])          # force TTL miss -> real _conn call
            # subcommand stage needs no DB (yields its list); every DB-backed stage yields NOTHING
            got = [c.text for c in m._mykb_completions(stage, stage)]
            assert got == (["ls", "show", "att", "help"] if stage == "" else []), (stage, got)
        # att-stage DB error (ids cached, attachment query raises):
        m._conn = good
        m._mykb_completions("att t_aaa ", "")              # warm the id cache
        def boom2():
            raise RuntimeError("db down")
        m._conn = boom2
        assert list(m._mykb_completions("att t_aaa ", "att t_aaa ")) == []
    finally:
        m._conn = good
        m._compl_cache.update(ts=0.0, ids=[])
        sys.modules.clear(); sys.modules.update(saved)


def t_register_completions_guarded():
    class Boom:  # module without the dict -> silent no-op, no exception
        pass

    fake_cc = Boom()
    fake_pkg = types.ModuleType("hermes_cli")
    fake_pkg.commands_completion = fake_cc
    saved = dict(sys.modules)
    sys.modules["hermes_cli"] = fake_pkg
    sys.modules["hermes_cli.commands_completion"] = fake_cc
    try:
        m._register_completions()  # must not raise, must not register
    finally:
        sys.modules.clear()
        sys.modules.update(saved)


def t_register_completions_registers():
    class FakeCC(types.ModuleType):
        _DYNAMIC_COMPLETIONS = {}

    cc = FakeCC("hermes_cli.commands_completion")
    pkg = types.ModuleType("hermes_cli")
    pkg.commands_completion = cc
    saved = dict(sys.modules)
    sys.modules["hermes_cli"] = pkg
    sys.modules["hermes_cli.commands_completion"] = cc
    try:
        m._register_completions()
        assert "/mykb" in cc._DYNAMIC_COMPLETIONS
        handler, single_word = cc._DYNAMIC_COMPLETIONS["/mykb"]
        assert handler is m._mykb_completions and single_word is False
    finally:
        sys.modules.clear()
        sys.modules.update(saved)


# ---------------------------------------------------------------- 4. script-embed security

def t_script_embed_inert():
    c = fresh()
    tasks, files, order = m._load(c)
    det = m._detail(c, tasks, files)
    html = m._widget_html(tasks, files, order, det)
    assert "</script><img" not in html, "card data must not break out of the script tag"
    assert "<\\/script>" in html or "<\\u0021" in html or "onerror" in html  # escaped copy present
    assert html.count("evil") == 1, "__DET__ token inside card title must NOT be re-substituted"
    # placeholders all substituted: only survivor is the literal inside the evil card's TITLE
    assert html.count("__DET__") == 1, "__DET__ placeholder re-substituted or title lost"
    for tok in ("__DATA__", "__PALETTE__", "__ORDER__", "__WEB__"):
        assert tok not in html, f"placeholder {tok} left unsubstituted"


def t_widget_template_chip_wiring():
    # Guard the FIXED bug class: every .rep chip the board draws must carry an openFile handler;
    # a regression to decorative chips (or a second chip row) re-breaks per-file opening.
    assert "ch.onclick=ev=>{ev.stopPropagation();openFile(card,t,i)}" in m.WIDGET
    assert m.WIDGET.count("el('div','rep'") == 1, "exactly one chip row (on the card) — no detail duplicates"
    assert "function openFile(" in m.WIDGET


# ---------------------------------------------------------------- runner

if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("t_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
