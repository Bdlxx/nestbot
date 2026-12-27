# UI 卡片样式草图（设计参考，不是正式模板）

同一份 `status` 示例数据（依星交流群 / 7 个插件开关）在 5 种版式下的对比。
全部 750px 宽；除了 `00_current.png` 走现有 `utils.status_card.render_status`，
其余是 `.tools/ui_card_mockups.py` 用 PIL 画的**设计草图**，只用来选方向，
还没按 `docs/UI_CARD_TEMPLATE_SPEC.md` 的 `Canvas` API 正式实现。

| 图 | 风格 | 适合用途 | 备注 |
|---|---|---|---|
| `00_current.png` | 现有默认（classic） | 状态 / 列表 | 白底圆角卡 + 开关行；信息清楚但偏平、空白多、像后台表单 |
| `01_bento_glass.png` | Bento Glass（深色、渐变玻璃、网格） | 状态仪表盘 / 统计概览 / 多模块首页 | 最有“哇”感；最适合 `status` 这种多开关/多指标；深色 + 语义霓虹色；PIL 要画渐变/模糊 |
| `02_editorial.png` | Editorial Paper（暖纸、杂志排版） | 状态 / 列表 / 公告 / 长文摘要 | 安静、有质感；大字 + 细线 + 大量留白；不依赖图片；窄屏下也耐看 |
| `03_soft_tonal.png` | Soft Tonal（浅色、大圆角、糖果色） | 状态 / 列表 / 引导 / 通知 / 排行 | Material 3 Expressive 方向；友好、明亮、最“通用”；颜色多但都低饱和 |
| `04_neo_brutal.png` | Neo-Brutalist（黑描边、高饱和色块、硬阴影） | 列表 / 活动 / 排行 / 轻松场景 | 非常抓眼、个性强；不适合告警/严肃场景；做一套可选模板很合适 |

## 参考来源（2026-12-27）

- Lark Card Style Guide：P0–P7 的“2 秒看懂 / 层级 / 分组 / ≤3 主色 / 语义一致”等标准
  https://github.com/larksuite/cli/blob/main/skills/lark-im/references/card/lark-im-card-style.md
- Dashboard Style Gallery：44 种 dashboard 风格的对照（Bento / Glassmorphism / Material 3 / Swiss / Neo-Brutalism / Editorial 等）
  https://github.com/nikunjgadhiya/dashboard-style-gallery
- Bento Grid 设计例子合集 https://muz.li/inspiration/bento-grid/
- Material 3 Expressive tonal containers / pill chips 的社区示例
  （GitHub 上的 M3 Expressive redesign 讨论）
- Apple Health summary cards（圆角卡：小图标 + 指标名 + 大数值 + 单位）方向的 UI 讨论

## 初步建议

如果只挑两套新模板先做：

1. **`bento`（深色 Bento Glass）**：当 `status` 的第二套模板，专门证明“新样式可以明显更好看”。
2. **`soft`（Soft Tonal）**：当通用日常模板，`status` / `list` 都能吃；浅色、文字多也不压抑。

`editorial` 可作为第三套“高质感安静款”，`neo_brutal` 是风格化彩蛋。
配色 token 与具体尺寸见 `docs/UI_CARD_TEMPLATE_SPEC.md` §11。
