# 小人书坊 · 视觉改版规范（Design Brief）

参考自 ui-ux-pro-max 的 **Editorial Grid / Magazine** 风格 + 印刷出版物质感。
目标：从"普通后台管理页"升级为"有文化质感的出版级工作台"。克制、留白、字重对比、细线分隔、纸墨色。

## 一、设计令牌（必须用 CSS 变量实现）

```
/* 纸墨色 */
--ink:        #1A1613;   /* 主文字，墨黑 */
--ink-soft:   #4A433B;   /* 次级文字 */
--muted:      #8B8175;   /* 辅助说明 */
--paper:      #F7F3EA;   /* 页面底色，宣纸 */
--paper-2:    #FDFBF5;   /* 卡片底 */
--line:       #E2D9C8;   /* 细分隔线 */
--line-soft:  #EFE8DA;   /* 更淡的线 */

/* 朱红（主强调）+ 赭金（次强调） */
--red:        #B3261E;
--red-deep:   #8A1B15;
--gold:       #A98B4B;

/* 状态 */
--ok:         #3F6B4E;
--warn:       #9A6A18;
--danger:     #B3261E;

/* 排版尺度（8px 基准） */
--fs-display: 40px;  --lh-display: 1.15;
--fs-h1: 30px;  --fs-h2: 22px;  --fs-h3: 17px;
--fs-body: 15px;  --lh-body: 1.75;
--fs-sm: 13px;  --fs-xs: 11.5px;

/* 间距 / 圆角 / 阴影 */
--sp-1: 4px; --sp-2: 8px; --sp-3: 12px; --sp-4: 16px; --sp-5: 24px; --sp-6: 32px; --sp-7: 48px;
--r-sm: 2px; --r-md: 4px; --r-lg: 8px;
--shadow-1: 0 1px 2px rgba(26,22,19,.05);
--shadow-2: 0 6px 24px -12px rgba(26,22,19,.18);
--shadow-lift: 0 14px 40px -18px rgba(26,22,19,.28);
--ease: cubic-bezier(.2,.6,.2,1);
```

## 二、版式规则

1. **标题走宋体（Songti SC / STSong / serif），正文走无衬线（PingFang SC）。** 标题字重 600，字距 .06em，可配 `font-feature-settings:"palt"`。
2. **英文与小号数字用 `Georgia, "Times New Roman", serif` 做点缀**（页码、日期、序号），呼应出版物。
3. **奢侈的留白**：区块之间 --sp-7，卡片内边距 20–24px，行高不小于 1.75。
4. **细线优先于色块**：分隔用 1px `--line`，卡片边框 1px `--line-soft`，不要用重投影和彩色描边。
5. **层级靠字重与字号，不靠颜色噪点**：一页最多 1 处朱红实心按钮。
6. **网格**：内容最大宽 1120px；列表用 `repeat(auto-fill,minmax(280px,1fr))`，gap 20px。

## 三、必须做出来的细节（这些决定"高级感"）

- 顶部导航：更薄（高度 56px），底色 `rgba(247,243,234,.86)` + `backdrop-filter:saturate(140%) blur(12px)`，底边 1px `--line`；品牌名用宋体 + 字距 .18em，其右侧带一枚 6px 朱红小方印。
- 按钮：`--r-sm` 直角、字距 .08em、`transition:160ms var(--ease)`；主按钮朱红实底，hover 变 `--red-deep` 并轻微上移 1px；幽灵按钮 1px `--line` 描边 + hover 时描边转朱红。
- 卡片：底 `--paper-2`，1px `--line-soft`，`--shadow-1`；hover 时 `--shadow-2` 且 `translateY(-2px)`，**不做彩色边框**。
- 缩略图墙：图片加 1px `--line` 内框 + 极淡外投影，像一张贴上去的印张；hover 微放大 1.02。
- 进度条：高 4px，底 `--line-soft`，填充朱红，圆角 0，过渡 300ms。
- 状态标签：不用彩色底块，改为「小圆点 + 文字」：`::before` 6px 圆点，颜色按状态（running 赭金/done 墨绿/failed 朱红/ready 灰蓝），字距 .06em。
- 表单：输入框无圆角、1px `--line` 底，focus 时底边转朱红 1px 且无外发光（`outline:none` + border-bottom-color）。
- 空状态：宋体大字 + 一句淡文案 + 一枚按钮，居中，上下留白 80px。
- 动效：仅 `opacity` / `transform`，时长 150–300ms，`@media (prefers-reduced-motion: reduce)` 全关。
- 响应式：375 / 768 / 1024 / 1440 四档不破版；手机上导航横向可滚，卡片单列。
- 可访问性：正文对比度 ≥4.5:1，`:focus-visible` 有 2px 朱红外描边，点击元素 `cursor:pointer`，图标一律 SVG 不用 emoji。

## 四、硬约束

- **不许改 HTML 里的 class 名和结构**（第一轮只改 `web/static/app.css`）。现有类名：nav / brand / link / grow / main / hero / sec-title / line / muted / grid / card / meta / tag(.running/.done/.failed/.ready) / bar / btn(.ghost/.mini/.grey) 等，改版要保证这些全部有样式且不破版。
- **不引外部 CDN 字体**，只用系统字体栈：`"Songti SC","STSong","SimSun",serif`、`-apple-system,"PingFang SC",sans-serif`、`Georgia,serif`。
- 不写 `!important`（除非覆盖浏览器默认表单样式）。
