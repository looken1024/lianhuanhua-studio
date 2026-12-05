"""模型调用层：OpenAI 兼容的 chat / image 接口，外加本地降级生成。"""
import asyncio
import base64
import io
import json
import os
import random
import re

import httpx

CHAT_TIMEOUT = 90
IMG_TIMEOUT = 180


# 支持参考图（图生图）的模型名关键词：用定妆图锁人物
REF_KEYS = ("image-edit", "qwen-image-edit", "seedream", "glm-image", "kontext", "nano-banana",
            "flash-image", "hunyuan-image", "image2image")


def guess_can_ref(model_name, base_url=""):
    n = (model_name or "").lower()
    return 1 if any(k in n for k in REF_KEYS) else 0


def usable(cfg):
    return bool(cfg and cfg.get("enabled") and cfg.get("base_url") and cfg.get("model_name"))


def _base(cfg):
    b = (cfg.get("base_url") or "").strip().rstrip("/")
    # 只给裸域名补 /v1；用户已写了版本路径（/v1、/v4 等）则原样使用
    if b and "://" in b:
        path = b.split("://", 1)[1]
        if "/" not in path:
            b += "/v1"
    return b


def _headers(cfg):
    h = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        h["Authorization"] = "Bearer " + cfg["api_key"]
    return h


def _origin(base):
    """取协议+域名，丢掉路径。"""
    b = (base or "").strip().rstrip("/")
    if "://" not in b:
        return b
    scheme, rest = b.split("://", 1)
    return scheme + "://" + rest.split("/", 1)[0]


def _native_image(cfg):
    """千问 AI 平台（qianwenaiapi）等 DashScope 原生协议：绘图不走 /images/generations。"""
    b = (cfg.get("base_url") or "").lower()
    if "qianwenaiapi" in b:
        return True
    return "/api/v1/" in b or b.endswith("/api/v1")


def _pick_image_url(data):
    out = data.get("output") or {}
    for ch in (out.get("choices") or []):
        for c in ((ch.get("message") or {}).get("content") or []):
            if c.get("image"):
                return c["image"]
    for r in (out.get("results") or []):
        if r.get("url"):
            return r["url"]
    for item in (data.get("data") or []):
        if item.get("url"):
            return item["url"]
    return None


def _json_from_text(text):
    if not text:
        raise ValueError("empty model output")
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("no json found")
    end = max(text.rfind("}"), text.rfind("]"))
    return json.loads(text[start:end + 1])


async def chat_json(cfg, system, user, temperature=0.7):
    payload = {
        "model": cfg["model_name"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }
    async with httpx.AsyncClient(timeout=CHAT_TIMEOUT) as client:
        r = await client.post(_base(cfg) + "/chat/completions", headers=_headers(cfg), json=payload)
        if r.status_code >= 400:
            payload.pop("response_format", None)
            r = await client.post(_base(cfg) + "/chat/completions", headers=_headers(cfg), json=payload)
        r.raise_for_status()
        data = r.json()
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
    return _json_from_text(content)


async def chat_text(cfg, system, user):
    payload = {
        "model": cfg["model_name"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.7,
    }
    async with httpx.AsyncClient(timeout=CHAT_TIMEOUT) as client:
        r = await client.post(_base(cfg) + "/chat/completions", headers=_headers(cfg), json=payload)
        r.raise_for_status()
        data = r.json()
    return (data.get("choices") or [{}])[0].get("message", {}).get("content", "")


async def test_model(cfg):
    if cfg.get("kind") == "image":
        data = await image_gen(cfg, "a small red apple on white background", 1024, 1024)
        return {"ok": bool(data), "message": f"生图成功，返回 {len(data or b'')} 字节"}
    text = await chat_text(cfg, "你是连通性测试助手。", "只回复 OK")
    return {"ok": bool(text.strip()), "message": (text or "")[:200]}


RETRY_CODES = (408, 409, 425, 429, 500, 502, 503, 504)
# 欠费/余额不足/Key 无效/无权限：重试没有意义，必须立刻停，否则会画出整本占位图
FATAL_CODES = (401, 402, 403)


class FatalImageError(RuntimeError):
    """绘图服务不可用（欠费、Key 无效、无权限），整本应中止而不是降级。"""


async def image_gen(cfg, prompt, w, h, tries=3, refs=None):
    """生图入口：连接抖动、限流、5xx 自动重试，避免整页降级成占位图。
    refs 为本地参考图路径列表（定妆图），仅对支持参考图的模型（can_ref）生效。"""
    refs = [p for p in (refs or []) if p and os.path.exists(p)] if (cfg or {}).get("can_ref") else []
    last = None
    for attempt in range(tries):
        try:
            # 第 2 次起强制 IPv4：该域名 AAAA 优先但本机 IPv6 出口常抖动，会 ConnectError
            kw = {"local_address": "0.0.0.0"} if attempt else {}
            async with httpx.AsyncClient(
                    timeout=IMG_TIMEOUT,
                    transport=httpx.AsyncHTTPTransport(retries=2, **kw)) as client:
                if _native_image(cfg):
                    return await _image_gen_native(client, cfg, prompt, w, h, refs)
                try:
                    return await _image_gen_openai(client, cfg, prompt, w, h, refs)
                except httpx.HTTPStatusError as e:
                    # 少数 MaaS 域名：OpenAI 路径存在但生图只走原生协议，回落一次
                    code = e.response.status_code if e.response is not None else 0
                    if code in (404, 405) and "maas" in (cfg.get("base_url") or ""):
                        return await _image_gen_native(client, cfg, prompt, w, h, refs)
                    raise
        except httpx.TransportError as e:          # 连接/读超时/协议错
            last = e
        except httpx.HTTPStatusError as e:
            code = e.response.status_code if e.response is not None else 0
            text = (e.response.text if e.response is not None else "")[:300]
            if code in FATAL_CODES:
                raise FatalImageError(f"{code} {text}") from e
            if code not in RETRY_CODES:
                raise
            last = e
        if attempt < tries - 1:
            await asyncio.sleep(1.5 * (attempt + 1))
    raise last


def _data_uri(path):
    with open(path, "rb") as f:
        raw = f.read()
    ext = os.path.splitext(path)[1].lower().lstrip(".") or "png"
    mime = {"jpg": "jpeg", "jpeg": "jpeg", "webp": "webp"}.get(ext, "png")
    return f"data:image/{mime};base64," + base64.b64encode(raw).decode()


async def _image_gen_openai(client, cfg, prompt, w, h, refs=None):
    """OpenAI 兼容绘图：尺寸不被支持时退到 1024x1024，部分厂商不认 response_format 时去掉再试。
    带参考图时走 image 字段（硅基流动 / 火山方舟同构），400 则丢掉参考图重试。"""
    base_url = cfg.get("base_url") or ""
    sizes = [f"{w}x{h}"]
    # 火山方舟要求总像素不低于 1280x720，模板的 1024x768 会被拒，先按面积等比放大
    if "ark.cn-beijing" in base_url and w * h < 1280 * 720:
        k = (1280 * 720 / max(1, w * h)) ** 0.5
        sizes = [f"{max(1280, int(w * k + 15) // 16 * 16)}x{max(720, int(h * k + 15) // 16 * 16)}"]
    sizes.append("1024x1024")
    refs = list(refs or [])
    last = None
    for size in sizes:
        for with_b64 in (True, False):
            payload = {"model": cfg["model_name"], "prompt": prompt, "n": 1, "size": size}
            if refs:
                uris = [_data_uri(p) for p in refs]
                payload["image"] = uris[0] if len(uris) == 1 else uris
            if "bigmodel" in base_url:
                payload["watermark_enabled"] = False   # 智谱：尽量申请无水印
            if "ark.cn-beijing" in base_url:
                payload["watermark"] = False           # 火山方舟：关水印
            if with_b64:
                payload["response_format"] = "b64_json"
            r = await client.post(_base(cfg) + "/images/generations", headers=_headers(cfg), json=payload)
            if r.status_code >= 400:
                last = r
                body = (r.text or "").lower()
                if refs and r.status_code in (400, 422):
                    refs = []          # 该模型不吃参考图，退回纯文本重试
                    payload.pop("image", None)
                    r = await client.post(_base(cfg) + "/images/generations", headers=_headers(cfg), json=payload)
                    if r.status_code >= 400:
                        last = r
                        body = (r.text or "").lower()
                    else:
                        r.raise_for_status()
                        item = (r.json().get("data") or [{}])[0]
                        if item.get("b64_json"):
                            return base64.b64decode(item["b64_json"])
                        if item.get("url"):
                            resp = await client.get(item["url"]); resp.raise_for_status()
                            return resp.content
                        raise ValueError("no image in response")
                if with_b64 and ("response_format" in body or "response format" in body):
                    continue           # 该厂商不支持 b64，去掉参数重试
                break                  # 换尺寸再试
            r.raise_for_status()
            item = (r.json().get("data") or [{}])[0]
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"])
            if item.get("url"):
                resp = await client.get(item["url"])
                resp.raise_for_status()
                return resp.content
            raise ValueError("no image in response")
    if last is not None:
        if last.status_code in FATAL_CODES:
            raise FatalImageError(f"{last.status_code} {last.text[:300]}")
        raise ValueError(f"image api failed: {last.status_code} {last.text[:200]}")


async def _image_gen_native(client, cfg, prompt, w, h, refs=None):
    """DashScope / 千问 AI 平台原生同步接口：multimodal-generation。"""
    url = _origin(cfg["base_url"]) + "/api/v1/services/aigc/multimodal-generation/generation"
    payload = {
        "model": cfg["model_name"],
        "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
        "parameters": {"size": f"{w}*{h}", "n": 1, "watermark": False},
    }
    r = await client.post(url, headers=_headers(cfg), json=payload)
    if r.status_code >= 400:
        raise httpx.HTTPStatusError(
            f"native image api failed: {r.status_code} {r.text[:300]}",
            request=r.request, response=r)
    image_url = _pick_image_url(r.json())
    if not image_url:
        raise ValueError("no image in native response")
    resp = await client.get(image_url)
    resp.raise_for_status()
    return resp.content


# ---------------------------------------------------------------- 本地降级

def fallback_questions(brief, template):
    seed = brief or "一个故事"
    return [
        {"id": "q1", "title": "主角是谁？", "type": "single",
         "options": [{"label": "少年", "desc": "十几岁的孩子，故事从他开始"},
                     {"label": "少女", "desc": "女性主角，心思细腻"},
                     {"label": "老人", "desc": "长者视角，回望一生"},
                     {"label": "动物", "desc": "以小动物为主角"}]},
        {"id": "q2", "title": "篇幅多长？", "type": "single",
         "options": [{"label": "8 页", "desc": "短小精悍，适合快速成书"},
                     {"label": f"{template.get('page_count', 12)} 页", "desc": "模板默认篇幅"},
                     {"label": "16 页", "desc": "叙事完整，节奏从容"},
                     {"label": "24 页", "desc": "长篇，可展开支线"}]},
        {"id": "q3", "title": "画风关键词？", "type": "single",
         "options": [{"label": template.get("name", "经典连环画"), "desc": "沿用所选模板画风"},
                     {"label": "更写实", "desc": "加强造型与光影细节"},
                     {"label": "更稚拙", "desc": "简化造型，儿童感更强"}]},
        {"id": "q4", "title": "整体基调？", "type": "single",
         "options": [{"label": "温暖励志", "desc": "结局向上，有光"},
                     {"label": "悬疑紧张", "desc": "保留悬念与压迫感"},
                     {"label": "幽默诙谐", "desc": "多包袱，轻松阅读"}]},
        {"id": "q5", "title": "还有什么必须交代的细节？（可留空）", "type": "text",
         "options": [], "allow_custom": True},
    ]


_CN_NUM = "一二三四五六七八九十"


def fallback_plan(title, brief, answers, template):
    pages = template.get("page_count", 12)
    for key, val in (answers or {}).items():
        if "页" in str(val):
            m = re.findall(r"\d+", str(val))
            if m:
                pages = max(6, min(30, int(m[0])))
    sentences = [s.strip() for s in re.split(r"[。！？\n]+", brief or "") if s.strip()]
    if len(sentences) < pages:
        sentences += [f"{title}·第 {i} 幕" for i in range(len(sentences), pages)]
    outline = [{"page": i + 1, "beat": sentences[i][:60]} for i in range(pages)]
    return {
        "title": title,
        "page_count": pages,
        "style": template.get("style_prompt", ""),
        "characters": [{"name": (answers.get("q1") or "主角"), "desc": "由原始需求推断，未接入文案模型"}],
        "outline": outline,
        "note": "本地降级方案：未配置可用的文案模型，以下结构由规则生成，可在启动后随时替换模型重做。",
        "degraded": True,
    }


def fallback_script(project, template, plan):
    pages = int(plan.get("page_count") or template.get("page_count", 12))
    outline = plan.get("outline") or []
    style = template.get("style_prompt", "")
    result = []
    for i in range(pages):
        beat = outline[i]["beat"] if i < len(outline) else f"{project['title']}·第 {i + 1} 页"
        caption = beat if len(beat) > 4 else f"{project['title']}，第{_CN_NUM[i % 10]}幕。"
        result.append({
            "idx": i + 1,
            "caption": caption,
            "prompt": f"{style}。画面内容：{beat}。单幅构图，主体居中，留白舒适，不出现任何文字。",
        })
    return {"pages": result, "degraded": True}


def fallback_image(page, template, project_title):
    """纯本地绘制占位画面：纸纹底 + 分层山形/人物剪影 + 页码，确保流程可跑通。"""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    w, h = template.get("canvas_w", 1024), template.get("canvas_h", 1024)
    img = Image.new("RGB", (w, h), "#f4efe3")
    d = ImageDraw.Draw(img)
    rng = random.Random(page.get("idx", 0) * 7919 + len(project_title))
    for i in range(140):
        x, y = rng.randint(0, w), rng.randint(0, h)
        c = rng.randint(238, 248)
        d.ellipse([x, y, x + rng.randint(2, 9), y + rng.randint(2, 9)], fill=(c, c - 4, c - 12))
    # 天空带
    top = int(h * 0.18)
    for y in range(top):
        k = y / max(1, top)
        d.line([(0, y), (w, y)], fill=(int(232 - 10 * k), int(224 - 14 * k), int(206 - 10 * k)))
    # 远景山形
    for layer, (col, base) in enumerate([((150, 158, 150), 0.52), ((108, 118, 112), 0.62), ((70, 78, 76), 0.72)]):
        pts = [(0, h)]
        x = 0
        while x <= w:
            pts.append((x, int(h * base + rng.randint(-h // 12, h // 12))))
            x += rng.randint(w // 8, w // 5)
        pts.append((w, h))
        d.polygon(pts, fill=col)
    # 主体剪影
    cx, cy, r = w // 2 + rng.randint(-w // 8, w // 8), int(h * 0.62), int(h * 0.09)
    d.ellipse([cx - r // 2, cy - r * 2, cx + r // 2, cy - r], fill=(58, 52, 48))
    d.polygon([(cx - r * 0.9, cy + r * 2.2), (cx + r * 0.9, cy + r * 2.2), (cx + r * 0.55, cy), (cx - r * 0.55, cy)],
              fill=(58, 52, 48))
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    d = ImageDraw.Draw(img)
    font = _font(int(h * 0.035))
    label = f"第 {page.get('idx', 1)} 页 · 降级占位画面"
    d.rounded_rectangle([24, 24, 24 + int(w * 0.52), 24 + int(h * 0.075)], radius=10, fill=(255, 255, 255))
    if font:
        d.text((36, 36), label, font=font, fill=(120, 96, 80))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


_FONT_CACHE = {}
_FONT_CANDIDATES = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
]


def _font(size):
    from PIL import ImageFont
    if size in _FONT_CACHE:
        return _FONT_CACHE[size]
    for path in _FONT_CANDIDATES:
        try:
            f = ImageFont.truetype(path, size)
            _FONT_CACHE[size] = f
            return f
        except Exception:
            continue
    _FONT_CACHE[size] = None
    return None
