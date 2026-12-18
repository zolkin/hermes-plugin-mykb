"""mykb HTTP backend — serves the self-rendering board widget as a standalone page.

Mounted by the gateway at /api/plugins/mykb/* (session-auth: browser fetches carry the
webapp login). This is what mobile/PWA gets from `/mykb ls`, since the ::preview widget
directive only renders inside the desktop chat frame.
"""
import importlib.util
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()


_mod = None
_mod_mtime = None


def _mykb():
    """Load the sibling plugin package (parent dir __init__.py) by path — reloaded when its
    mtime changes (plugin hot-edit), works regardless of how the gateway imported the plugin
    half. A first-load race across the threadpool at worst double-imports; last writer wins."""
    global _mod, _mod_mtime
    p = Path(__file__).resolve().parents[1] / "__init__.py"
    mtime = p.stat().st_mtime
    if _mod is None or mtime != _mod_mtime:
        spec = importlib.util.spec_from_file_location("mykb_backend_parent", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _mod, _mod_mtime = mod, mtime
    return _mod


@router.get("/widget", response_class=HTMLResponse)
def widget():
    try:
        mod = _mykb()
        con = mod._conn()
        try:
            tasks, files, order = mod._load(con)
            html = mod._widget_html(tasks, files, order, mod._detail(con, tasks, files), standalone=True)
        finally:
            con.close()
        return HTMLResponse(html)
    except Exception as e:  # details to the log only; the page stays generic (no path leaks)
        import logging
        logging.getLogger(__name__).exception("mykb widget render failed")
        return HTMLResponse(
            "<html><body style='font:14px ui-sans-serif;padding:20px'>mykb: board error — see the gateway log</body></html>",
            status_code=500)
