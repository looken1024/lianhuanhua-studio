# 小人书坊（XRS Studio）产品与技术规格

本地运行的小人书（连环画 / 绘本）生产平台。单机、单用户、无云依赖（除用户自己配置的模型 API）。

## 1. 技术栈（硬性约束）

- 后端：Python 3 + FastAPI + Uvicorn，单一进程 `python3 app.py` 启动，默认 `http://127.0.0.1:8000`
- 存储：SQLite（`data/app.db`），无 ORM 重框架，可用 sqlite3 或 SQLModel；库表用 SQL 迁移脚本初始化
- 前端：原生 HTML + CSS + JS，不使用 npm / 构建工具 / 外部 CDN（必须离线可用），中文界面
- HTTP 客户端：httpx（调用 OpenAI 兼容接口）
- 图片与排版：Pillow（占位画面、文字排版、页边框）；PDF 用 fpdf2（纯 Python，无系统依赖）
- 所有依赖写进 `requirements.txt`，提供 `run.sh`（创建 venv、装依赖、启动）
- 代码模块化：`app.py` 只做装配，业务拆到 `core/`（llm、workflow、render、store）、`web/`（路由）、`web/static/`

## 2. 数据模型

- `models`：id, name, kind(chat|image), provider_label, base_url, api_key, model_name, extra_json, enabled, created_at
  - chat 与 image 分开配置；支持多家并存，模板/项目里可选择用哪一个
  - 提供「连通性测试」接口：chat 发一条极短请求；image 生一张 64x64 图
- `templates`：id, name, description, style_prompt（画风提示词）, negative_prompt, layout(单页单图|上下两格|四格), page_count_default(8-24), canvas_size(如 1024x1024), aspect, narration_style(旁白风格), font_style, palette, extra_json, enabled
  - 预置 4 个模板：经典连环画（黑白线描）、水彩绘本、国风工笔、儿童卡通
- `projects`：id, title, user_brief（原始需求）, template_id, chat_model_id, image_model_id, status(draft|clarifying|ready|running|done|failed|canceled), clarifications_json, script_json, created_at, updated_at, output_dir
- `pages`：id, project_id, index, panel_text（该页文案）, image_prompt, image_path, status(pending|running|done|failed), error, elapsed_ms
- `jobs`：id, project_id, kind, status, progress(0-100), stage, message, started_at, finished_at, log_json
- `events`：项目事件流（供 SSE 回放），id, project_id, ts, level, type, payload_json

## 3. 功能

### 3.1 模型管理
列表 / 新增 / 编辑 / 删除 / 启用停用 / 连通性测试；API Key 展示时脱敏；支持自定义 base_url（OpenAI 兼容：`/chat/completions`、`/images/generations`）。

### 3.2 模板管理
列表 / 新增 / 编辑 / 删除 / 复制；字段同上；提供「模板预览」：用占位画面渲染一页示例，直观看到排版与配色。

### 3.3 创作工作流（核心）

1. **输入需求**：标题 + 自由文本需求 + 选模板 + 选模型（chat/image）。
2. **澄清阶段**：调用 chat 模型，把需求转成 3–6 个结构化澄清问题（单选/多选/短文本，每项带 2–4 个候选与说明）；用户逐题作答，可跳过采用默认；再次「补充澄清」可追加问题。全部答完 → 生成《制作方案》（页数、画风、人物设定、分页大纲），用户可确认或让模型重写一次。
3. **制作阶段**（后台任务，必须可见进度）：
   - 阶段 1：生成分镜脚本（每页：文案 + 画面提示词），逐页落库
   - 阶段 2：逐页生图（并发 2），每完成一页立刻推送到前端，图片即时可见（中间结果）
   - 阶段 3：排版合成，产出 `book.html`（单文件、内嵌图片）与 `book.pdf`
   - 阶段 4：完成，成品可在线预览、下载
4. **进度与中间结果**：SSE 通道 `/api/projects/{id}/events`，前端显示阶段、百分比、日志、已出页面缩略图墙；支持失败页重试、整体取消、从中断处继续。
5. **降级**：未配置可用模型 / 接口失败时，走本地降级生成（Pillow 画占位画面、模板化文案），保证流程可跑通，并在界面明确标注「降级产物」。

## 4. 产物

```
output/<project_id>/
  pages/p01.png ... pNN.png
  book.html     # 单文件成品，可直接浏览器打开 / 打印
  book.pdf
  script.json   # 分镜与提示词
```

## 5. 交互与界面

页面：`/` 项目列表（卡片+状态）｜`/new` 新建（需求→澄清→方案确认）｜`/project/{id}` 制作详情（进度、页面墙、成品）｜`/models` 模型管理｜`/templates` 模板管理。
风格：暖白纸感 + 朱红主色，衬线标题，干净留白，移动端与桌面端都可用。

## 6. 验收标准

- 断网（除模型 API 外）可完整启动、浏览所有页面
- 无任何可用模型配置时，完整流程仍能跑到成品（降级模式）
- 配置真实 OpenAI 兼容模型后，澄清、脚本、逐页生图、HTML/PDF 全部走真实模型
- 刷新页面后进度与中间结果不丢（状态在库里，SSE 可回放）
- 单页生图失败不影响整本，可单独重试
- 代码无硬编码密钥；API Key 只存本地 db 且接口脱敏
