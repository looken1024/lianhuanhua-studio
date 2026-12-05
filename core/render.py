"""排版与成品渲染：单页合成、单文件 HTML、PDF。"""
import base64
import io
import os

from PIL import Image, ImageDraw
from core import brand
from core.llm import _font

CAPTION_RATIO = 0.16
MARGIN_RATIO = 0.035


def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if draw.textlength(cur + ch, font=font) <= max_w:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def compose_page(raw, caption, template, idx):
    """把模型出的图排进模板版面：外框、留白、底部旁白栏、页码。返回 PNG bytes。"""
    w, h = int(template.get("canvas_w", 1024)), int(template.get("canvas_h", 1024))
    layout = template.get("layout") or "single"
    page = Image.new("RGB", (w, h), "#fbf8f1")
    art = Image.open(io.BytesIO(raw)).convert("RGB") if raw else Image.new("RGB", (w, h), "#eee7d8")

    m = int(min(w, h) * MARGIN_RATIO)
    cap_h = int(h * CAPTION_RATIO)
    art_h = h - 2 * m - cap_h
    art_w = w - 2 * m

    if layout == "四格":
        gw, gh = art_w // 2, art_h // 2
        for r in range(2):
            for c in range(2):
                src = art.crop((c * art.width // 2, r * art.height // 2,
                                (c + 1) * art.width // 2, (r + 1) * art.height // 2))
                src = src.resize((gw, gh))
                page.paste(src, (m + c * gw, m + r * gh))
        for c in (1,):
            ImageDraw.Draw(page).line([(m + c * gw, m), (m + c * gw, m + art_h)], fill="#ffffff", width=4)
        ImageDraw.Draw(page).line([(m, m + gh), (m + art_w, m + gh)], fill="#ffffff", width=4)
    else:
        art = art.resize((art_w, art_h))
        page.paste(art, (m, m))

    d = ImageDraw.Draw(page)
    d.rectangle([m - 2, m - 2, m + art_w + 1, m + art_h + 1], outline="#c8bda8", width=2)

    # 旁白栏
    cap_top = m + art_h + int(h * 0.012)
    d.rectangle([m, cap_top, m + art_w, h - m], fill="#fbf6ea")
    d.line([(m, cap_top - 1), (m + art_w, cap_top - 1)], fill="#d8cdb8", width=1)
    font = _font(max(14, int(h * 0.032)))
    small = _font(max(11, int(h * 0.024)))
    text = (caption or "").strip()
    if font:
        lines = _wrap(d, text, font, art_w - int(w * 0.05))
        line_h = int(font.size * 1.55)
        y = cap_top + int(h * 0.018)
        for line in lines[:3]:
            d.text((m + int(w * 0.022), y), line, font=font, fill="#3d352c")
            y += line_h
        if small:
            d.text((m + art_w - int(w * 0.09), h - m - int(h * 0.03)), f"{idx:02d}", font=small, fill="#9a8b74")
    buf = io.BytesIO()
    page.save(buf, "PNG")
    return buf.getvalue()



def build_cover(project, template, page_count):
    """封面页：HTML 与 PDF 共用同一张图，保证两处看到的是同一份内容。"""
    w, h = template.get("canvas_w", 1024), template.get("canvas_h", 1024)
    img = Image.new("RGB", (w, h), "#f4efe3")
    d = ImageDraw.Draw(img)
    # 纸纹
    import random
    rng = random.Random(7)
    for _ in range(900):
        x, y = rng.randint(0, w - 1), rng.randint(0, h - 1)
        v = rng.randint(226, 238)
        d.point((x, y), fill=(v, v - 6, v - 16))
    d.rectangle([28, 28, w - 28, h - 28], outline=(58, 48, 36), width=3)
    d.rectangle([40, 40, w - 40, h - 40], outline=(150, 132, 104), width=1)

    title = str(project.get("title") or "")
    f_title = _font(int(h * 0.11))
    f_sub = _font(int(h * 0.033))
    f_small = _font(int(h * 0.026))

    def center(text, font, y, fill):
        if not font:
            return
        tw = d.textlength(text, font=font)
        d.text(((w - tw) / 2, y), text, font=font, fill=fill)

    center(title, f_title, h * 0.34, (44, 36, 26))
    d.line([w * 0.30, h * 0.50, w * 0.70, h * 0.50], fill=(120, 104, 80), width=2)
    center(str(template.get("name") or "小人书"), f_sub, h * 0.535, (98, 84, 64))
    center(f"共 {page_count} 页", f_small, h * 0.585, (98, 84, 64))
    center(f"{brand.name()} 制作", f_small, h * 0.86, (140, 124, 98))

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def build_html(project, pages, template, out_path):
    """单文件成品：图片内联 base64，可直接打开与打印。"""
    parts = []
    try:
        cover_b64 = base64.b64encode(build_cover(project, template, len(pages))).decode()
    except Exception:
        cover_b64 = ""
    for p in pages:
        try:
            with open(p["image_path"], "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
        except Exception:
            b64 = ""
        parts.append(f"""
      <figure class="pg">
        <img src="data:image/png;base64,{b64}" alt="第 {p['idx']} 页">
        <figcaption><span class="n">{p['idx']:02d}</span>{_esc(p['caption'])}</figcaption>
      </figure>""")
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{_esc(project['title'])} · 小人书</title>
<style>
  body {{ margin:0; background:#e9e3d6; font-family:"Songti SC","STSong",serif; color:#3d352c; }}
  .book {{ max-width: {template.get('canvas_w', 1024)}px; margin: 40px auto; padding: 28px; background:#fbf8f1;
           box-shadow: 0 18px 60px rgba(60,48,30,.18); }}
  h1 {{ text-align:center; font-size:30px; letter-spacing:.18em; margin:8px 0 4px; }}
  .meta {{ text-align:center; color:#9a8b74; font-size:13px; margin-bottom:24px; letter-spacing:.08em; }}
  figure {{ margin:0 0 26px; }}
  img {{ width:100%; display:block; border:1px solid #d8cdb8; }}
  figcaption {{ font-size:15px; line-height:1.9; padding:10px 6px 0; }}
  .n {{ color:#b23a2e; margin-right:10px; font-variant-numeric:tabular-nums; }}
  @media print {{ body{{background:#fff}} .book{{box-shadow:none;margin:0;padding:0}} figure{{page-break-after:always}} }}
</style></head>
<body><div class="book">
<figure class="pg cover"><img src="data:image/png;base64,{cover_b64}" alt="封面"></figure>
{''.join(parts)}
</div></body></html>"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return out_path


def build_pdf(pages, out_path, project=None, template=None):
    from fpdf import FPDF
    if not pages:
        return None
    first = Image.open(pages[0]["image_path"])
    w_mm = 210
    h_mm = w_mm * first.height / first.width
    pdf = FPDF(unit="mm", format=(w_mm, h_mm))
    pdf.set_auto_page_break(False)
    if project is not None:
        try:
            cb = build_cover(project, template or {}, len(pages))
            pdf.add_page()
            pdf.image(io.BytesIO(cb), x=0, y=0, w=w_mm, h=h_mm)
        except Exception:
            pass
    for p in pages:
        try:
            pdf.add_page()
            pdf.image(p["image_path"], x=0, y=0, w=w_mm, h=h_mm)
        except Exception:
            continue
    pdf.output(out_path)
    return out_path


def _esc(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def preview_page(template):
    """模板预览用：无图也能看到版面与配色。"""
    from core.llm import fallback_image
    w, h = template.get("canvas_w", 1024), template.get("canvas_h", 1024)
    blank = Image.new("RGB", (w, h), "#e6dfd0")
    d = ImageDraw.Draw(blank)
    for i in range(0, w, 48):
        d.line([(i, 0), (i, h)], fill="#ede7da", width=2)
    for j in range(0, h, 48):
        d.line([(0, j), (w, j)], fill="#ede7da", width=2)
    buf = io.BytesIO()
    blank.save(buf, "PNG")
    raw = buf.getvalue()
    cap = {
        "single": "单页单图：一整幅画面 + 底部旁白栏。此处演示模板留白比例与字距。",
        "四格": "四格：一页切四格，适合儿童卡通节奏。此处演示分格线与旁白位置。",
    }.get(template.get("layout"), "单页单图示意")
    return compose_page(raw, cap, template, 1)
