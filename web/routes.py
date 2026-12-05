"""HTTP 路由：模型/模板管理、项目与工作流、SSE 事件流。"""
import asyncio
import json
import os

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from core import artifacts, brand, llm, render, store, workflow

router = APIRouter()
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _mask(key):
    if not key:
        return ""
    return key[:4] + "…" + key[-4:] if len(key) > 8 else "…"


def _model_out(m):
    d = dict(m)
    d["api_key_masked"] = _mask(m.get("api_key", ""))
    d.pop("api_key", None)
    return d


# ------------------------------------------------------------------ 模型

@router.get("/api/models")
def list_models():
    return [_model_out(m) for m in store.rows("SELECT * FROM models ORDER BY id DESC")]


@router.post("/api/models")
async def create_model(request: Request):
    data = await request.json()
    if not data.get("name") or not data.get("base_url") or not data.get("model_name"):
        return JSONResponse({"error": "名称、base_url、模型名必填"}, status_code=400)
    can_ref = data.get("can_ref")
    if can_ref is None:
        can_ref = llm.guess_can_ref(data["model_name"], data["base_url"])
    mid = store.execute(
        "INSERT INTO models (name,kind,provider_label,base_url,api_key,model_name,extra,can_ref,enabled,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (data["name"], data.get("kind", "chat"), data.get("provider_label", ""), data["base_url"],
         data.get("api_key", ""), data["model_name"], "{}", 1 if can_ref else 0,
         1 if data.get("enabled", True) else 0, store.now()))
    return _model_out(store.row("SELECT * FROM models WHERE id=?", (mid,)))


@router.put("/api/models/{mid}")
async def update_model(mid: int, request: Request):
    data = await request.json()
    m = store.row("SELECT * FROM models WHERE id=?", (mid,))
    if not m:
        return JSONResponse({"error": "不存在"}, status_code=404)
    fields = {}
    for k in ("name", "kind", "provider_label", "base_url", "model_name"):
        if k in data:
            fields[k] = data[k]
    if data.get("api_key"):
        fields["api_key"] = data["api_key"]
    if "enabled" in data:
        fields["enabled"] = 1 if data["enabled"] else 0
    if "can_ref" in data:
        fields["can_ref"] = 1 if data["can_ref"] else 0
    elif fields.get("model_name"):
        fields["can_ref"] = llm.guess_can_ref(fields["model_name"], fields.get("base_url", ""))
    store.update("models", mid, **fields)
    return _model_out(store.row("SELECT * FROM models WHERE id=?", (mid,)))


@router.delete("/api/models/{mid}")
def delete_model(mid: int):
    store.execute("DELETE FROM models WHERE id=?", (mid,))
    return {"ok": True}


@router.post("/api/models/{mid}/test")
async def test_model(mid: int):
    m = store.row("SELECT * FROM models WHERE id=?", (mid,))
    if not m:
        return JSONResponse({"error": "不存在"}, status_code=404)
    try:
        return await llm.test_model(m)
    except Exception as e:
        return {"ok": False, "message": f"{type(e).__name__}: {str(e)[:300]}"}


# ------------------------------------------------------------------ 模板

@router.get("/api/templates")
def list_templates():
    return store.rows("SELECT * FROM templates ORDER BY id ASC")


@router.post("/api/templates")
async def create_template(request: Request):
    d = await request.json()
    tid = store.execute(
        """INSERT INTO templates (name,description,style_prompt,negative_prompt,layout,page_count,canvas_w,canvas_h,
           narration,enabled,extra,created_at) VALUES (?,?,?,?,?,?,?,?,?,1,'{}',?)""",
        (d.get("name") or "未命名模板", d.get("description", ""), d.get("style_prompt", ""),
         d.get("negative_prompt", ""), d.get("layout", "single"), int(d.get("page_count", 12)),
         int(d.get("canvas_w", 1024)), int(d.get("canvas_h", 1024)), d.get("narration", ""), store.now()))
    return store.row("SELECT * FROM templates WHERE id=?", (tid,))


@router.put("/api/templates/{tid}")
async def update_template(tid: int, request: Request):
    d = await request.json()
    fields = {}
    for k in ("name", "description", "style_prompt", "negative_prompt", "layout", "narration"):
        if k in d:
            fields[k] = d[k]
    for k in ("page_count", "canvas_w", "canvas_h"):
        if k in d:
            fields[k] = int(d[k])
    if "enabled" in d:
        fields["enabled"] = 1 if d["enabled"] else 0
    store.update("templates", tid, **fields)
    return store.row("SELECT * FROM templates WHERE id=?", (tid,))


@router.delete("/api/templates/{tid}")
def delete_template(tid: int):
    store.execute("DELETE FROM templates WHERE id=?", (tid,))
    return {"ok": True}


@router.post("/api/templates/{tid}/preview")
async def preview_template(tid: int):
    t = store.row("SELECT * FROM templates WHERE id=?", (tid,))
    if not t:
        return JSONResponse({"error": "不存在"}, status_code=404)
    png = await asyncio.to_thread(render.preview_page, t)
    return Response(png, media_type="image/png")


# ------------------------------------------------------------------ 项目

@router.get("/api/projects")
def list_projects():
    pl = store.rows("SELECT * FROM projects ORDER BY id DESC")
    for p in pl:
        p["pages_total"] = store.row("SELECT COUNT(*) c FROM pages WHERE project_id=?", (p["id"],))["c"]
        p["pages_done"] = store.row(
            "SELECT COUNT(*) c FROM pages WHERE project_id=? AND status LIKE 'done%'", (p["id"],))["c"]
    return pl


@router.post("/api/projects")
async def create_project(request: Request):
    d = await request.json()
    if not d.get("title"):
        return JSONResponse({"error": "标题必填"}, status_code=400)
    pid = store.execute(
        """INSERT INTO projects (title,brief,template_id,chat_model_id,image_model_id,status,clarifications,plan,
           script,output_dir,created_at,updated_at) VALUES (?,?,?,?,?, 'draft','{}','{}','{}','',?,?)""",
        (d["title"], d.get("brief", ""), d.get("template_id"), d.get("chat_model_id"),
         d.get("image_model_id"), store.now(), store.now()))
    return store.row("SELECT * FROM projects WHERE id=?", (pid,))


@router.get("/api/projects/{pid}/state")
def project_state(pid: int):
    p = store.row("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        return JSONResponse({"error": "不存在"}, status_code=404)
    p["clarifications"] = store.loads(p["clarifications"], {})
    p["plan"] = store.loads(p["plan"], {})
    p["script"] = store.loads(p["script"], {})
    pages = store.rows("SELECT * FROM pages WHERE project_id=? ORDER BY idx", (pid,))
    for pg in pages:
        pg["url"] = f"/output/{pid}/pages/p{pg['idx']:02d}.png" if pg["image_path"] else ""
    job = store.row("SELECT * FROM jobs WHERE project_id=?", (pid,))
    tpl = store.row("SELECT * FROM templates WHERE id=?", (p["template_id"],)) if p["template_id"] else None
    chars = store.rows("SELECT * FROM characters WHERE project_id=? ORDER BY idx", (pid,))
    for c in chars:
        c["url"] = f"/output/{pid}/characters/c{c['idx']:02d}.png" if c["image_path"] else ""
    return {"project": p, "pages": pages, "characters": chars, "job": job, "template": tpl,
            "has_html": os.path.exists(os.path.join(store.OUTPUT_DIR, str(pid), "book.html")),
            "has_pdf": os.path.exists(os.path.join(store.OUTPUT_DIR, str(pid), "book.pdf"))}


@router.post("/api/projects/{pid}/clarify")
async def do_clarify(pid: int):
    try:
        return await workflow.clarify(pid)
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=500)


@router.post("/api/projects/{pid}/answers")
async def submit_answers(pid: int, request: Request):
    d = await request.json()
    try:
        return await workflow.plan(pid, d.get("answers") or {})
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=500)


@router.post("/api/projects/{pid}/start")
async def do_start(pid: int):
    try:
        workflow.start(pid)
        return {"ok": True}
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=400)


@router.post("/api/projects/{pid}/cancel")
def do_cancel(pid: int):
    return {"ok": workflow.cancel(pid)}


@router.post("/api/projects/{pid}/rebuild")
def project_rebuild(pid: int):
    """按当前品牌/模板重新合成成品，不重跑生图。"""
    try:
        info = artifacts.rebuild(pid)
        return {"ok": True, **info}
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=400)


@router.post("/api/projects/{pid}/characters")
async def gen_characters(pid: int, request: Request):
    """生成/补齐人物定妆图；force=true 时全部重画。"""
    try:
        d = {}
        try:
            d = await request.json()
        except Exception:
            pass
        rows = await workflow.ensure_characters(pid, force=bool((d or {}).get("force")))
        for c in rows:
            c["url"] = f"/output/{pid}/characters/c{c['idx']:02d}.png" if c["image_path"] else ""
        if not rows:
            return JSONResponse({"error": "分镜里还没有人物设定，先开始制作生成分镜"}, status_code=400)
        return {"characters": rows}
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=400)


@router.post("/api/characters/{cid}/retry")
async def character_retry(cid: int, request: Request):
    d = await request.json()
    try:
        c = await workflow.retry_character(int(d.get("project_id")), cid)
        c["url"] = f"/output/{c['project_id']}/characters/c{c['idx']:02d}.png" if c["image_path"] else ""
        return {"ok": True, "character": c}
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=400)


@router.post("/api/pages/{page_id}/retry")
async def page_retry(page_id: int, request: Request):
    d = await request.json()
    try:
        pg = await workflow.retry_page(int(d.get("project_id")), page_id)
        return {"ok": True, "page": pg}
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=400)


@router.get("/api/projects/{pid}/events")
async def events(pid: int, request: Request, after: int = 0):
    async def gen():
        q = workflow.subscribe(pid)
        try:
            for e in store.rows("SELECT * FROM events WHERE project_id=? AND id>? ORDER BY id LIMIT 500", (pid, after)):
                yield f"data: {e['payload']}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            workflow.unsubscribe(pid, q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ 页面

def _page(name):
    """静态页里只写 {{BRAND}} 占位符，品牌名统一从 core.brand 注入。"""
    path = os.path.join(STATIC, name)
    with open(path, encoding="utf-8") as f:
        html = f.read()
    html = (html.replace("{{BRAND_MAIN}}", brand.main_part())
                .replace("{{BRAND_LAST}}", brand.last_part())
                .replace("{{BRAND}}", brand.name()))
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})


@router.get("/")
def index():
    """首页即制作向导：从定主题开始，分三步走完流程。"""
    return _page("new.html")


@router.get("/projects")
def projects_page():
    """全部作品列表（历史制作）。"""
    return _page("index.html")


@router.get("/new")
def new_page():
    return _page("new.html")


@router.get("/models")
def models_page():
    return _page("models.html")


@router.get("/templates")
def templates_page():
    return _page("templates.html")


@router.get("/project/{pid}")
def project_page(pid: int):
    return _page("project.html")


@router.put("/api/pages/{page_id}")
async def page_update(page_id: int, request: Request):
    d = await request.json()
    try:
        pid = int(d.get("project_id"))
        store.execute(
            "UPDATE pages SET caption=?, prompt=? WHERE id=? AND project_id=?",
            (d.get("caption") or "", d.get("prompt") or "", page_id, pid),
        )
        pg = await workflow.retry_page(pid, page_id)
        return {"ok": True, "page": pg}
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, status_code=400)
