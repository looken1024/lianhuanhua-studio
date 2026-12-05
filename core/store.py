"""SQLite 存储层：建表、种子数据、通用读写。"""
import json
import os
import sqlite3
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
DB_PATH = os.path.join(DATA_DIR, "app.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS models (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'chat',
  provider_label TEXT DEFAULT '',
  base_url TEXT NOT NULL DEFAULT '',
  api_key TEXT NOT NULL DEFAULT '',
  model_name TEXT NOT NULL DEFAULT '',
  extra TEXT DEFAULT '{}',
  can_ref INTEGER DEFAULT 0,
  enabled INTEGER DEFAULT 1,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS templates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  style_prompt TEXT DEFAULT '',
  negative_prompt TEXT DEFAULT '',
  layout TEXT DEFAULT 'single',
  page_count INTEGER DEFAULT 12,
  canvas_w INTEGER DEFAULT 1024,
  canvas_h INTEGER DEFAULT 1024,
  narration TEXT DEFAULT '',
  enabled INTEGER DEFAULT 1,
  extra TEXT DEFAULT '{}',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  brief TEXT DEFAULT '',
  template_id INTEGER,
  chat_model_id INTEGER,
  image_model_id INTEGER,
  status TEXT DEFAULT 'draft',
  clarifications TEXT DEFAULT '{}',
  plan TEXT DEFAULT '{}',
  script TEXT DEFAULT '{}',
  output_dir TEXT DEFAULT '',
  degraded INTEGER DEFAULT 0,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS pages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL,
  idx INTEGER NOT NULL,
  caption TEXT DEFAULT '',
  prompt TEXT DEFAULT '',
  image_path TEXT DEFAULT '',
  status TEXT DEFAULT 'pending',
  error TEXT DEFAULT '',
  elapsed_ms INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_pages_project ON pages(project_id, idx);
CREATE TABLE IF NOT EXISTS characters (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL,
  idx INTEGER DEFAULT 0,
  name TEXT NOT NULL,
  look TEXT DEFAULT '',
  image_path TEXT DEFAULT '',
  status TEXT DEFAULT 'pending',
  error TEXT DEFAULT '',
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_characters_project ON characters(project_id, idx);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER,
  stage TEXT DEFAULT '',
  progress INTEGER DEFAULT 0,
  message TEXT DEFAULT '',
  status TEXT DEFAULT 'idle',
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER,
  ts TEXT,
  type TEXT,
  payload TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_project ON events(project_id, id);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT
);
"""

SEED_TEMPLATES = [
    {
        "name": "经典连环画",
        "description": "黑白线描、方框留白、寸楷旁白，1960 年代小人书气质",
        "style_prompt": "1960年代中国连环画风格黑白线描插画，单线勾勒，密集排线阴影，纸质泛黄，无彩色，构图平实，人物写实偏漫画化，画面上方留白不出现文字",
        "negative_prompt": "彩色，照片感，3D渲染，水彩，油画，现代UI元素，文字，水印",
        "layout": "single", "page_count": 12, "canvas_w": 1024, "canvas_h": 768,
        "narration": "第三人称，克制、白描，一句话点出画面动作或心理",
    },
    {
        "name": "水彩绘本",
        "description": "透明水彩、柔和晕染、大留白，适合温暖叙事",
        "style_prompt": "柔和透明水彩绘本插画，颜色清新通透，纸纹可见，轻微晕染边缘，温馨自然光，儿童绘本构图，画面中不出现文字",
        "negative_prompt": "写实照片，黑白，高对比，赛博朋克，文字，噪点",
        "layout": "single", "page_count": 16, "canvas_w": 1024, "canvas_h": 1024,
        "narration": "温柔的第一人称或第三人称，句子短，多用感官细节",
    },
    {
        "name": "国风工笔",
        "description": "工笔重彩、绢本底色、朱砂与石青，东方叙事",
        "style_prompt": "中国国风工笔重彩插画，绢本米色底，细线勾描，朱砂、石青、墨色配色，山石云气纹样，古典人物服饰考究，画面中不出现文字",
        "negative_prompt": "照片，西方油画，卡通，粗线条，文字，暗黑",
        "layout": "single", "page_count": 12, "canvas_w": 768, "canvas_h": 1024,
        "narration": "古典白话，略带文言语感，四字短语收尾",
    },
    {
        "name": "儿童卡通",
        "description": "粗描边、饱和色、圆润造型，面向低龄读者",
        "style_prompt": "儿童卡通插画，粗黑描边，高饱和明快配色，圆润可爱造型，简洁背景，平涂加单层阴影，画面中不出现文字",
        "negative_prompt": "写实，暗色调，复杂细节，恐怖，文字",
        "layout": "四格", "page_count": 8, "canvas_w": 1024, "canvas_h": 1024,
        "narration": "口语化，短句，多用拟声词和对话",
    },
]


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        # 老库补列：models.can_ref 标记该模型是否吃得下参考图
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(models)").fetchall()]
        if "can_ref" not in cols:
            conn.execute("ALTER TABLE models ADD COLUMN can_ref INTEGER DEFAULT 0")
        count = conn.execute("SELECT COUNT(*) c FROM templates").fetchone()["c"]
        if count == 0:
            for t in SEED_TEMPLATES:
                conn.execute(
                    """INSERT INTO templates (name,description,style_prompt,negative_prompt,layout,
                       page_count,canvas_w,canvas_h,narration,enabled,extra,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,1,'{}',?)""",
                    (t["name"], t["description"], t["style_prompt"], t["negative_prompt"],
                     t["layout"], t["page_count"], t["canvas_w"], t["canvas_h"],
                     t["narration"], now()),
                )


def rows(sql, params=()):
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(sql, params=()):
    r = rows(sql, params)
    return r[0] if r else None


def execute(sql, params=()):
    with connect() as conn:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def update(table, id_, **fields):
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    execute(f"UPDATE {table} SET {sets} WHERE id=?", tuple(fields.values()) + (id_,))


def loads(value, default):
    if not value:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def dumps(value):
    return json.dumps(value, ensure_ascii=False)
