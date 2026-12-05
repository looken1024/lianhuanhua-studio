"""成品合成：把已完成的分页重新生成 book.html / book.pdf。

单页重画、改名、换模板后都可以调用，不需要重跑生图。
"""
import os

from core import render, store


def rebuild(pid):
    p = store.row("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        raise ValueError("作品不存在")
    pages = [dict(r) for r in store.rows(
        "SELECT * FROM pages WHERE project_id=? AND image_path!='' ORDER BY idx", (pid,))]
    if not pages:
        raise ValueError("还没有可用的页图")
    tpl = {}
    if p["template_id"]:
        row = store.row("SELECT * FROM templates WHERE id=?", (p["template_id"],))
        tpl = dict(row) if row else {}
    out_dir = os.path.join(store.OUTPUT_DIR, str(pid))
    os.makedirs(out_dir, exist_ok=True)
    html_path = os.path.join(out_dir, "book.html")
    pdf_path = os.path.join(out_dir, "book.pdf")
    render.build_html(dict(p), pages, tpl, html_path)
    try:
        render.build_pdf(pages, pdf_path, dict(p), tpl)
    except Exception:
        pdf_path = ""
    return {"pages": len(pages), "html": html_path, "pdf": pdf_path}


def rebuild_all_done():
    """品牌或版式变更后，把所有已完成作品重新合成一遍。"""
    done = []
    for p in store.rows("SELECT id FROM projects WHERE status='done' ORDER BY id"):
        try:
            rebuild(p["id"])
            done.append(p["id"])
        except Exception:
            continue
    return done
