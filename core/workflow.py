"""工作流编排：澄清、方案、分镜、逐页生图、合成成品，以及事件推送。"""
import asyncio
import json
import os
import re
import time

from core import llm, render, store

QUEUES = {}
TASKS = {}
CANCEL = set()

CLARIFY_SYS = """你是小人书（连环画）编辑部的策划编辑。用户会给出一个故事需求，你要先澄清，再动手。
只输出 JSON，结构：{"questions":[{"id":"q1","title":"问题","type":"single|multi|text","options":[{"label":"选项","desc":"一句说明"}],"allow_custom":false}]}
要求：3-6 个问题；单题 2-4 个选项；问题要具体到这个故事（主角、时代、篇幅、画风、基调、结局、细节），不要空泛；ordinal id 依次 q1..qn。"""

PLAN_SYS = """你是小人书编辑部主任。根据需求与澄清答案，出一份可执行的制作方案。
只输出 JSON：{"title":"书名","page_count":8-24的整数,"style":"画风描述","characters":[{"name":"","desc":""}],"outline":[{"page":1,"beat":"这一页写什么"}],"note":"一句话备注"}
要求：page_count 与用户选择一致；outline 数量必须等于 page_count；每页 beat 是一句话的动作或情节，不要写抽象的"情感升华"。"""

PLAN_CHECK_SYS = """你是连环画的责任编辑，负责校验故事大纲的时序与因果。
只输出 JSON：{"issues":[{"page":3,"problem":"一句话说明"}],"fixed_outline":[{"page":1,"beat":"改写后的这一页"}]}
检查规则：1) 关键道具（兵器、法宝、信件、令牌等）在角色得到之前，不得出现、展示或使用；2) 人物在登场之前不得出现；3) 情节因果顺序必须成立（不能先果后因）；4) fixed_outline 的页数与原大纲完全一致，只改有问题的页，其余原样复制；5) 没有问题时 issues 为空数组、fixed_outline 原样返回。"""

SCRIPT_SYS = """你是连环画脚本作者。把制作方案写成逐页分镜。
只输出 JSON：
{"characters":[{"name":"人物名","look":"固定外形 20-40 字：年龄、脸型、发型、体格、衣着款式与颜色"}],
 "pages":[{"idx":1,"caption":"旁白文案，20-60字","prompt":"给画师的画面指令：本页动作、场景、光线、镜头，不出现文字"}]}
要求：页数严格等于方案 page_count；characters 覆盖全书出场人物与关键动物，每个人的 look 只定义一次、全书通用；look 里绝对不要写兵器、法宝、扇子、拂尘之类的随身物件（这些随剧情变化，写进当期 prompt）；prompt 不要再重复外形描述，只写本页发生什么、手上拿什么；旁白用 template 的叙述风格；不出现"图中写着"之类的文字要求。"""


async def emit(pid, type_, payload=None, level="info"):
    msg = {
        "ts": time.strftime("%H:%M:%S"),
        "type": type_,
        "level": level,
        "payload": payload or {},
    }
    store.execute("INSERT INTO events (project_id, ts, type, payload) VALUES (?,?,?,?)",
                  (pid, msg["ts"], type_, store.dumps(msg)))
    for q in list(QUEUES.get(pid, ())):
        try:
            q.put_nowait(msg)
        except Exception:
            pass


def subscribe(pid):
    q = asyncio.Queue()
    QUEUES.setdefault(pid, set()).add(q)
    return q


def unsubscribe(pid, q):
    s = QUEUES.get(pid)
    if s:
        s.discard(q)
        if not s:
            QUEUES.pop(pid, None)


def set_job(pid, stage, progress, message, status="running"):
    existing = store.row("SELECT id FROM jobs WHERE project_id=?", (pid,))
    if existing:
        store.update("jobs", existing["id"], stage=stage, progress=progress,
                     message=message, status=status, updated_at=store.now())
    else:
        store.execute("INSERT INTO jobs (project_id, stage, progress, message, status, updated_at) VALUES (?,?,?,?,?,?)",
                      (pid, stage, progress, message, status, store.now()))


def _models(pid):
    p = store.row("SELECT * FROM projects WHERE id=?", (pid,))
    tpl = store.row("SELECT * FROM templates WHERE id=?", (p["template_id"],)) if p["template_id"] else None
    chat = llm_cfg = store.row("SELECT * FROM models WHERE id=?", (p["chat_model_id"],)) if p["chat_model_id"] else None
    image = store.row("SELECT * FROM models WHERE id=?", (p["image_model_id"],)) if p["image_model_id"] else None
    return p, tpl, llm_cfg, image


def _norm_questions(raw, template, brief):
    qs = (raw or {}).get("questions") if isinstance(raw, dict) else raw
    if not isinstance(qs, list) or not qs:
        raise ValueError("no questions")
    out = []
    for i, q in enumerate(qs[:6]):
        q = q if isinstance(q, dict) else {"title": str(q)}
        opts = []
        for o in (q.get("options") or [])[:4]:
            if isinstance(o, dict):
                opts.append({"label": str(o.get("label") or o.get("value") or ""),
                             "desc": str(o.get("desc") or o.get("description") or "")})
            elif isinstance(o, str):
                opts.append({"label": o, "desc": ""})
        out.append({
            "id": str(q.get("id") or f"q{i + 1}"),
            "title": str(q.get("title") or q.get("question") or f"问题 {i + 1}"),
            "type": q.get("type") if q.get("type") in ("single", "multi", "text") else "single",
            "options": opts,
            "allow_custom": bool(q.get("allow_custom", False)),
        })
    return out


async def clarify(pid):
    p, tpl, chat, _ = _models(pid)
    set_job(pid, "澄清", 5, "正在分析需求，准备澄清问题")
    await emit(pid, "stage", {"stage": "澄清", "message": "分析需求"})
    questions, degraded = None, False
    if llm.usable(chat):
        try:
            raw = await llm.chat_json(chat, CLARIFY_SYS,
                                      f"书名：{p['title']}\n需求：{p['brief']}\n模板画风：{(tpl or {}).get('style_prompt','')}")
            questions = _norm_questions(raw, tpl or {}, p["brief"])
            await emit(pid, "log", {"message": "文案模型已生成澄清问题"})
        except Exception as e:
            await emit(pid, "warn", {"message": f"澄清调用失败，改用本地规则：{e}"})
    if not questions:
        questions = llm.fallback_questions(p["brief"], tpl or {})
        degraded = True
    clar = {"questions": questions, "answers": {}, "degraded": degraded}
    store.update("projects", pid, clarifications=store.dumps(clar), status="clarifying", updated_at=store.now())
    set_job(pid, "澄清", 15, "等待回答澄清问题", status="waiting")
    await emit(pid, "questions", {"questions": questions, "degraded": degraded})
    return clar


async def plan(pid, answers):
    p, tpl, chat, _ = _models(pid)
    clar = store.loads(p["clarifications"], {})
    qs = clar.get("questions", [])
    clar["answers"] = answers or {}
    store.update("projects", pid, clarifications=store.dumps(clar), status="clarifying", updated_at=store.now())
    set_job(pid, "方案", 20, "正在生成制作方案")
    await emit(pid, "stage", {"stage": "方案", "message": "生成方案"})
    ans_text = "\n".join(f"{q['title']}={answers.get(q['id'], '（未答）')}" for q in qs)
    result = None
    if llm.usable(chat):
        try:
            raw = await llm.chat_json(chat, PLAN_SYS,
                                      f"书名：{p['title']}\n需求：{p['brief']}\n画风模板：{(tpl or {}).get('style_prompt','')}\n澄清：\n{ans_text}")
            if raw.get("outline") and raw.get("page_count"):
                result = raw
                result["degraded"] = False
        except Exception as e:
            await emit(pid, "warn", {"message": f"方案生成失败，降级：{e}"})
    if not result:
        result = llm.fallback_plan(p["title"], p["brief"], answers, tpl or {})
    elif llm.usable(chat) and not result.get("degraded"):
        # 大纲时序自检：兵器提前出现、人物提前登场这类错误，必须在分镜之前拦住
        try:
            chk = await llm.chat_json(
                chat, PLAN_CHECK_SYS,
                f"书名：{p['title']}\n人物：{store.dumps(result.get('characters') or [])}\n"
                f"大纲：{store.dumps(result.get('outline') or [])}")
            issues = chk.get("issues") or []
            fixed = chk.get("fixed_outline") or []
            if issues and len(fixed) == len(result.get("outline") or []):
                result["outline"] = [{"page": int(o.get("page", i + 1)), "beat": str(o.get("beat", ""))}
                                     for i, o in enumerate(fixed)]
                brief_issues = "；".join(f"第{x.get('page')}页：{x.get('problem')}" for x in issues[:4])
                await emit(pid, "log", {"message": f"方案自检修正 {len(issues)} 处时序问题：{brief_issues}"})
            elif not issues:
                await emit(pid, "log", {"message": "方案自检通过，时序无冲突"})
        except Exception as e:
            await emit(pid, "warn", {"message": f"方案自检跳过：{str(e)[:100]}"})
    store.update("projects", pid, plan=store.dumps(result), status="ready", updated_at=store.now())
    set_job(pid, "方案", 25, "方案就绪，等待制作", status="waiting")
    await emit(pid, "plan", {"plan": result})
    return result


async def _script(pid):
    p, tpl, chat, _ = _models(pid)
    planj = store.loads(p["plan"], {})
    if llm.usable(chat):
        try:
            raw = await llm.chat_json(chat, SCRIPT_SYS,
                                      f"方案：{store.dumps(planj)}\n画风：{(tpl or {}).get('style_prompt','')}\n"
                                      f"叙述风格：{(tpl or {}).get('narration','')}")
            pages = raw.get("pages") or []
            if len(pages) >= 4:
                norm = [{"idx": i + 1, "caption": str(x.get("caption", "")),
                         "prompt": str(x.get("prompt", ""))} for i, x in enumerate(pages)]
                chars = [{"name": str(c.get("name", "")).strip(),
                          "look": str(c.get("look") or c.get("desc") or "").strip()}
                         for c in (raw.get("characters") or [])
                         if str(c.get("name", "")).strip()]
                return {"pages": norm, "characters": chars, "degraded": False}
            raise ValueError("too few pages")
        except Exception as e:
            await emit(pid, "warn", {"message": f"分镜生成失败，降级：{e}"})
    return llm.fallback_script(p, tpl or {}, planj)


CHAR_PROMPT = ("人物定妆照：{name}。{look}。单人，全身站姿，正面，双手自然垂放、手中不持任何兵器或道具，"
               "浅灰纯色背景，从头到脚完整入画不裁切，线条干净，画面中不出现任何文字、边框、水印、logo。")


def _char_defs(script, plan):
    """取全书人物外形定义（分镜优先，方案兜底），最多 4 个，控制定妆成本。"""
    raw = (script or {}).get("characters") or (plan or {}).get("characters") or []
    out = []
    for c in raw:
        name = str(c.get("name", "")).strip()
        look = str(c.get("look") or c.get("desc") or "").strip()
        if name:
            out.append({"name": name, "look": look})
    return out[:4]


async def _gen_character(pid, row, tpl, image_model):
    """单独生成一张人物定妆图，作为后续每页生图的参考图。"""
    t0 = time.time()
    store.execute("UPDATE characters SET status='running', error='' WHERE id=?", (row["id"],))
    await emit(pid, "character_start", {"name": row["name"]})
    style = (tpl or {}).get("style_prompt", "")
    neg = (tpl or {}).get("negative_prompt", "")
    prompt = (style + "。" if style else "") + CHAR_PROMPT.format(name=row["name"], look=row["look"] or row["name"])
    if neg:
        prompt += f"避免：{neg}。"
    path = os.path.join(store.OUTPUT_DIR, str(pid), "characters", f"c{row['idx']:02d}.png")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if not llm.usable(image_model):
            raise RuntimeError("未配置可用的绘图模型")
        raw = await llm.image_gen(image_model, prompt, 768, 1024)
        with open(path, "wb") as f:
            f.write(raw)
        store.execute("UPDATE characters SET status='done', image_path=?, error='', updated_at=? WHERE id=?",
                      (path, store.now(), row["id"]))
        await emit(pid, "character", {"name": row["name"], "url": f"/output/{pid}/characters/c{row['idx']:02d}.png",
                                      "ms": int((time.time() - t0) * 1000)})
        return True
    except llm.FatalImageError:
        store.execute("UPDATE characters SET status='failed', error='绘图服务不可用（欠费/Key 无效）', updated_at=? WHERE id=?",
                      (store.now(), row["id"]))
        raise
    except Exception as e:
        store.execute("UPDATE characters SET status='failed', error=?, updated_at=? WHERE id=?",
                      (str(e)[:300], store.now(), row["id"]))
        await emit(pid, "warn", {"message": f"{row['name']} 的定妆图没画成，本册暂用文字设定：{str(e)[:120]}"})
        return False


async def ensure_characters(pid, script=None, plan=None, tpl=None, image_model=None, force=False):
    """对齐人物表并补齐缺失的定妆图；返回当前人物行。"""
    p = store.row("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        return []
    tpl = tpl if tpl is not None else (store.row("SELECT * FROM templates WHERE id=?", (p["template_id"],)) if p["template_id"] else None)
    if image_model is None and p["image_model_id"]:
        image_model = store.row("SELECT * FROM models WHERE id=?", (p["image_model_id"],))
    defs = _char_defs(script if script is not None else store.loads(p["script"], {}),
                      plan if plan is not None else store.loads(p["plan"], {}))
    if not defs:
        return []
    existing = store.rows("SELECT * FROM characters WHERE project_id=? ORDER BY idx", (pid,))
    rows = []
    for i, d in enumerate(defs):
        cur = next((x for x in existing if x["name"] == d["name"]), None)
        if cur:
            store.update("characters", cur["id"], idx=i + 1, look=d["look"])
            rows.append(store.row("SELECT * FROM characters WHERE id=?", (cur["id"],)))
        else:
            cid = store.execute(
                "INSERT INTO characters (project_id, idx, name, look, status, updated_at) VALUES (?,?,?,?, 'pending', ?)",
                (pid, i + 1, d["name"], d["look"], store.now()))
            rows.append(store.row("SELECT * FROM characters WHERE id=?", (cid,)))
    keep = {r["id"] for r in rows}
    for x in existing:
        if x["id"] not in keep:
            store.execute("DELETE FROM characters WHERE id=?", (x["id"],))
    todo = [r for r in rows if force or not (r["image_path"] and os.path.exists(r["image_path"]))]
    for r in todo:
        await _gen_character(pid, r, tpl, image_model)
    return store.rows("SELECT * FROM characters WHERE project_id=? ORDER BY idx", (pid,))


def character_refs(pid):
    """已生成好的定妆图，按顺序返回 [(名字, 本地路径)]。"""
    rows = store.rows("SELECT * FROM characters WHERE project_id=? ORDER BY idx", (pid,))
    return [(r["name"], r["image_path"]) for r in rows if r["image_path"] and os.path.exists(r["image_path"])]


def character_bible(script, plan):
    """把人物外形整理成每页都要带上的固定设定，保证全书形象一致。"""
    chars = (script or {}).get("characters") or (plan or {}).get("characters") or []
    rows = []
    for c in chars:
        name = str(c.get("name", "")).strip()
        look = str(c.get("look") or c.get("desc") or "").strip()
        if name and look:
            rows.append(f"- {name}：{look}")
    if not rows:
        return ""
    return ("【人物设定·全书通用】\n" + "\n".join(rows) +
            "\n同一人物在每一页都保持同一张脸、同一发型、同一套衣着与配色，不得换装、改年龄或改变体型；"
            "未在本页出场的人物不要画进来。\n"
            "兵器、法宝、随身物件只按本页画面指令出现：本页没写到的兵器不要画，人物尚未得到的兵器更不能提前出现；"
            "参考图里的物件仅作外形参考，不得凭空带入画面。\n\n")


async def _gen_page(pid, page, tpl, image_model, bible="", refs=None):
    t0 = time.time()
    store.execute("UPDATE pages SET status='running' WHERE id=?", (page["id"],))
    await emit(pid, "page_start", {"idx": page["idx"]})
    raw, degraded = None, False
    if llm.usable(image_model):
        try:
            prompt = (bible + page["prompt"]) if bible else page["prompt"]
            if refs:
                names = "、".join(n for n, _ in refs)
                prompt = (f"【参考图】依次为{names}的定妆照；画中人物必须与参考图同脸型、同发型、同衣着与配色，"
                          f"不得换人、改年龄或改变体型。\n" + prompt)
            raw = await llm.image_gen(image_model, prompt,
                                      tpl.get("canvas_w", 1024), tpl.get("canvas_h", 1024),
                                      refs=[pth for _, pth in refs] if refs else None)
        except llm.FatalImageError as e:
            store.execute("UPDATE pages SET status='failed', error=? WHERE id=?",
                          (f"绘图服务不可用：{str(e)[:160]}", page["id"]))
            raise
        except Exception as e:
            await emit(pid, "warn", {"message": f"第 {page['idx']} 页生图失败，降级占位：{e}"})
    if not raw:
        p = store.row("SELECT * FROM projects WHERE id=?", (pid,))
        raw = await asyncio.to_thread(llm.fallback_image, page, tpl, p["title"])
        degraded = True
    final = await asyncio.to_thread(render.compose_page, raw, page["caption"], tpl, page["idx"])
    path = os.path.join(store.OUTPUT_DIR, str(pid), "pages", f"p{page['idx']:02d}.png")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(final)
    ms = int((time.time() - t0) * 1000)
    store.execute("UPDATE pages SET status=?, image_path=?, error='', elapsed_ms=? WHERE id=?",
                  ("done_degraded" if degraded else "done", path, ms, page["id"]))
    await emit(pid, "page", {"idx": page["idx"], "caption": page["caption"],
                             "url": f"/output/{pid}/pages/p{page['idx']:02d}.png",
                             "ms": ms, "degraded": degraded})
    return degraded


async def _run(pid):
    p, tpl, chat, image_model = _models(pid)
    out_dir = os.path.join(store.OUTPUT_DIR, str(pid))
    os.makedirs(out_dir, exist_ok=True)
    store.update("projects", pid, status="running", output_dir=out_dir, updated_at=store.now())
    set_job(pid, "分镜", 8, "正在生成分镜脚本")
    await emit(pid, "stage", {"stage": "分镜", "message": "开始制作"})
    try:
        script = store.loads(p["script"], {})
        planj = store.loads(p["plan"], {})
        if not script.get("pages"):
            script = await _script(pid)
            store.update("projects", pid, script=store.dumps(script), updated_at=store.now())
            store.execute("DELETE FROM pages WHERE project_id=?", (pid,))
            for item in script["pages"]:
                store.execute("INSERT INTO pages (project_id, idx, caption, prompt, status) VALUES (?,?,?,?, 'pending')",
                              (pid, item["idx"], item["caption"], item["prompt"]))
            await emit(pid, "log", {"message": f"分镜完成，共 {len(script['pages'])} 页",
                                    "degraded": script.get("degraded", False)})
        pages = store.rows("SELECT * FROM pages WHERE project_id=? ORDER BY idx", (pid,))
        if not pages and script.get("pages"):
            for item in script["pages"]:
                store.execute("INSERT INTO pages (project_id, idx, caption, prompt, status) VALUES (?,?,?,?, 'pending')",
                              (pid, item["idx"], item["caption"], item["prompt"]))
            pages = store.rows("SELECT * FROM pages WHERE project_id=? ORDER BY idx", (pid,))
        if not pages:
            raise RuntimeError("没有分镜页面")

        set_job(pid, "定妆", 14, "先给出场人物画定妆图")
        await emit(pid, "stage", {"stage": "定妆", "message": "生成人物定妆图"})
        chars = await ensure_characters(pid, script, planj, tpl, image_model)
        refs = character_refs(pid)
        if chars:
            ok = sum(1 for c in chars if c["image_path"])
            await emit(pid, "log", {"message": f"人物定妆 {ok}/{len(chars)} 张" + (
                "，逐页生图会用它们锁人物" if refs and (image_model or {}).get("can_ref") else "（当前模型不吃参考图，仅作文字锚点）")})

        # 断点续画：已有成图且文件还在的页直接跳过，重跑只补缺页
        todo = [pg for pg in pages
                if not (pg["status"].startswith("done") and pg["image_path"] and os.path.exists(pg["image_path"]))]
        skipped = len(pages) - len(todo)
        set_job(pid, "生图", 20, f"逐页绘制，共 {len(pages)} 页" + (f"（跳过已完成 {skipped} 页）" if skipped else ""))
        if skipped:
            await emit(pid, "log", {"message": f"已有 {skipped} 页成图，本次只画 {len(todo)} 页"})
        sem = asyncio.Semaphore(2)
        done_count = 0
        fatal = {"err": None}

        async def worker(pg):
            nonlocal done_count
            if pid in CANCEL or fatal["err"]:
                return
            async with sem:
                if pid in CANCEL or fatal["err"]:
                    return
                try:
                    await _gen_page(pid, pg, tpl, image_model, character_bible(script, planj), refs)
                except llm.FatalImageError as e:
                    fatal["err"] = e
                    store.execute("UPDATE pages SET status='failed', error=? WHERE id=?",
                                  (f"绘图服务不可用：{str(e)[:200]}", pg["id"]))
                    await emit(pid, "error", {"message": f"绘图服务不可用，停止后续页面：{str(e)[:160]}"})
                    return
                except Exception as e:
                    store.execute("UPDATE pages SET status='failed', error=? WHERE id=?", (str(e)[:300], pg["id"]))
                    await emit(pid, "page_failed", {"idx": pg["idx"], "error": str(e)[:200]})
                done_count += 1
                prog = 20 + int(65 * done_count / max(1, len(pages)))
                set_job(pid, "生图", prog, f"已完成 {done_count}/{len(pages)} 页")

        await asyncio.gather(*[worker(pg) for pg in todo])
        if fatal["err"]:
            raise llm.FatalImageError(str(fatal["err"]))

        if pid in CANCEL:
            store.update("projects", pid, status="canceled", updated_at=store.now())
            set_job(pid, "已取消", 0, "任务已取消", status="canceled")
            await emit(pid, "canceled", {})
            return

        set_job(pid, "合成", 88, "排版并生成 HTML / PDF")
        await emit(pid, "stage", {"stage": "合成", "message": "合成成品"})
        pages = store.rows("SELECT * FROM pages WHERE project_id=? AND image_path!='' ORDER BY idx", (pid,))
        html_path = os.path.join(out_dir, "book.html")
        pdf_path = os.path.join(out_dir, "book.pdf")
        await asyncio.to_thread(render.build_html, p, pages, tpl or {}, html_path)
        try:
            await asyncio.to_thread(render.build_pdf, pages, pdf_path, p, tpl or {})
        except Exception as e:
            pdf_path = ""
            await emit(pid, "warn", {"message": f"PDF 生成失败：{e}"})
        with open(os.path.join(out_dir, "script.json"), "w", encoding="utf-8") as f:
            f.write(store.dumps({"plan": store.loads(p["plan"], {}), "script": script}))

        degraded = any(x["status"] == "done_degraded" for x in pages) or script.get("degraded")
        store.update("projects", pid, status="done", degraded=1 if degraded else 0, updated_at=store.now())
        set_job(pid, "完成", 100, "成品已生成", status="done")
        await emit(pid, "done", {
            "html": f"/output/{pid}/book.html",
            "pdf": f"/output/{pid}/book.pdf" if pdf_path else "",
            "pages": len(pages),
            "degraded": bool(degraded),
        })
    except llm.FatalImageError as e:
        msg = f"绘图模型不可用，已中止（不会用占位图充数）：{str(e)[:200]}"
        store.update("projects", pid, status="failed", updated_at=store.now())
        set_job(pid, "失败", 0, msg, status="failed")
        await emit(pid, "error", {"message": msg})
    except Exception as e:
        store.update("projects", pid, status="failed", updated_at=store.now())
        set_job(pid, "失败", 0, f"失败：{e}", status="failed")
        await emit(pid, "error", {"message": str(e)[:300]})
    finally:
        TASKS.pop(pid, None)
        CANCEL.discard(pid)


def start(pid):
    p = store.row("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        raise ValueError("项目不存在")
    if p["status"] == "running":
        raise ValueError("已在制作中")
    CANCEL.discard(pid)
    loop = asyncio.get_running_loop()
    TASKS[pid] = loop.create_task(_run(pid))
    return TASKS[pid]


def cancel(pid):
    CANCEL.add(pid)
    task = TASKS.get(pid)
    if task and not task.done():
        # 只置标记，让当前页画完自然停下，避免半个文件
        return True
    return False


async def retry_page(pid, page_id):
    p, tpl, _, image_model = _models(pid)
    pg = store.row("SELECT * FROM pages WHERE id=? AND project_id=?", (page_id, pid))
    if not pg:
        raise ValueError("页面不存在")
    store.execute("UPDATE pages SET status='pending', error='' WHERE id=?", (page_id,))
    bible = character_bible(store.loads(p["script"], {}), store.loads(p["plan"], {}))
    await _gen_page(pid, pg, tpl, image_model, bible, character_refs(pid))
    pages = store.rows("SELECT * FROM pages WHERE project_id=? AND image_path!='' ORDER BY idx", (pid,))
    out_dir = os.path.join(store.OUTPUT_DIR, str(pid))
    await asyncio.to_thread(render.build_html, p, pages, tpl or {}, os.path.join(out_dir, "book.html"))
    await emit(pid, "log", {"message": f"第 {pg['idx']} 页已重绘，成品已更新"})
    return store.row("SELECT * FROM pages WHERE id=?", (page_id,))


async def retry_character(pid, cid):
    """重画一张定妆图（不影响已生成的页面）。"""
    p, tpl, _, image_model = _models(pid)
    c = store.row("SELECT * FROM characters WHERE id=? AND project_id=?", (cid, pid))
    if not c:
        raise ValueError("人物不存在")
    ok = await _gen_character(pid, c, tpl, image_model)
    if pid not in CANCEL:
        await emit(pid, "log", {"message": f"{c['name']} 的定妆图已重画" if ok else f"{c['name']} 的定妆图仍失败"})
    return store.row("SELECT * FROM characters WHERE id=?", (cid,))
