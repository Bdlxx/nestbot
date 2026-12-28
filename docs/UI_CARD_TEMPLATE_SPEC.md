# NestBot UI 卡片模板编写规范 v1

> 本文是 **模板作者（人 / GPT）的实现契约**，不是主程序实现计划。
> 目标读者：要写一个图片卡片模板的人或模型（`status` / `list` / P1 用途都适用）。
> 相关设计已经确认：PIL 直绘（不引浏览器）；声明式数据 + 底层 `Canvas` 原语；
> 模板按 **用途 purpose** 注册；同用途可有多套模板；主程序负责校验、渲染入口、
> 发送和降级；做好的模板要能先看示例图再接入。

---

## 0. 一句话任务

写一个 Python 模块，放在 `utils/ui_card/templates/<purpose>/<name>.py`，
暴露一个 `TEMPLATE`（`TemplateSpec`）对象和 `draw(data) -> Canvas` 函数；
模板用主程序给的 `Canvas` 原语把该用途的一份 `data` 画成 **750px 宽** 的
PNG 卡片（由引擎保存），不读文件、不联网、不依赖账户上下文、不直接使用 Pillow。

---

## 1. 名词

| 名词 | 含义 |
|---|---|
| 用途 `purpose` | 一份固定的**数据结构契约**。例如 `status` = 状态类卡片，`list` = 条目列表类卡片。模板只处理自己的用途。 |
| 模板 `template` | 某个用途下的一套**版式实现**。同一用途可以有 `classic`、`compact`、`editorial` 等多套。 |
| `TemplateSpec` | 模板模块暴露的元数据 + `draw` 函数，供主程序注册表发现。 |
| `Canvas` | 主程序提供的 PIL 绘图原语封装；模板唯一的绘图接口。 |
| `classic` | `status` / `list` 必需保留的内置基线模板：分别对应旧 `render_status` / `render_model_list`。新模板不能占用这个 name。其它用途的默认模板可以叫 `soft` 等。 |

主程序侧已确认：
- 模块落点 `utils/ui_card/`（插件唯一依赖面是 `utils.*`）。
- 公共入口（另一个任务实现）：`render(purpose, data, *, template=None) -> bytes`、
  `send_card(event, purpose, data, *, template=None, fallback_text=None) -> bool`、
  `list_purposes()`、`list_templates(purpose=None)`、`validate(purpose, data)`。
- `render` 返回 PNG 的 `bytes`，不落盘；`send_card` 渲染后走
  `send_message(event, [{"type":"image","data":{"file":"base64://..."}}])`，
  渲染/发送异常时用 `fallback_text` 兜底（没有则只记日志返回 False）。
- 实例 `config.json` 有 `UI_CARD_TEMPLATES`（purpose → template 名），
  **每次渲染现读**；单次调用 `template=` 优先；都没有就取该用途 `is_default` 的模板。
- 设置页已加「渲染」tab（设置内独立页）：按用途给用户选择模板，并用每个模板的
  `sample_data` 实渲染图做预览（`/api/bot/<n>/ui-cards/template` + `.../preview/...`）。
  投稿/审核是后续独立网页的事（见附录 B）。

**模板作者不需要实现上面这些，只需要按下面的契约写模板文件。**

---

## 2. 目录与文件约定

```
utils/ui_card/
├─ __init__.py              # 主程序公共 API（不要动）
├─ canvas.py                # Canvas（不要动）
├─ registry.py              # TemplateSpec / 注册（不要动）
└─ templates/
   ├─ status/
   │  ├─ classic.py         # 基线（已有/主程序维护，name="classic"）
   │  ├─ <name>.py          # ← 你写的新模板
   │  └─ ...
   ├─ list/
   │  ├─ classic.py
   │  └─ <name>.py
   └─ ...
```

- 一个模板 = 一个 `.py` 文件；文件名 = 模板 `name`（小写 snake_case）。
- 模板模块**只能**在顶层暴露：
  - `TEMPLATE: TemplateSpec`
  - `draw(data: dict) -> Canvas`
- 允许的 import：`from utils.ui_card.canvas import Canvas`、
  `from utils.ui_card.registry import TemplateSpec`，以及标准库的
  `math` / `typing`（可选）。**不要 import PIL / requests / os / subprocess /
  utils.config / utils.account / 其他插件**。
- 不在 import 期做任何事：不读文件、不发网络、不创建线程、不打印、不修改全局变量。
- 不读取当前账号/config；模板是纯函数 `data -> Canvas`。
- 不修改传入的 `data`（不能对 `data["rows"]` 等就地 `.sort()` / `.append()`；
  要排序先 `sorted(...)` 或自己建列表）。

---

## 3. 用途（purpose）v1 数据契约

主程序已把**全部输入**归一化成下面的字段。字段名全是 snake_case；
**不要发明别的键**；未知字段忽略。所有字符串都是 `str`，布尔是真正的 `bool`。
列表可能为空；缺可选键时用 `data.get(...)` 取默认值。
**模板不得依赖未列出的字段。**

### 3.1 `status` — 状态类

覆盖现有 `#状态`（群插件开关行）与 `#在线状态`（实例在线状态块），
两种形态可以同时出现在一张卡里。

```jsonc
{
  "title": "依星交流群",                 // 必填，非空 str
  "subtitle": "群号 315471269 · 2026-12-27 10:00", // 可缺省，str
  "avatar": null,                       // 可缺省。ImageSource：本地绝对路径 str /
                                        // bytes(PNG/JPG)；null/加载失败时模板要能画兜底
  "rows": [                             // 可缺省 / []：开关状态行（#状态 的插件开关）
    {
      "name": "词库",                    // 必填 str
      "on": true,                       // 必填 bool
      "kind": "on",                     // 可缺省："on" | "off" | "mode"
                                        // 缺省 = on ? "on" : "off"；"mode" 用强调色
      "indent": false,                  // 可缺省 bool（子项缩进）
      "label": "",                      // 可缺省 str（右侧小字，如 "普通"/"伪人"）
      "command": "开启/关闭词库"        // 可缺省 str：插件开关命令提示（纯展示，不执行）
    }
  ],
  "sections": [                         // 可缺省 / []：实例在线状态块（#在线状态）
    {
      "name": "依星",                    // 必填 str
      "sub": "740979632 · 合并版",       // 可缺省 str
      "overall": "on",                  // 必填："on" | "off" | "unknown"
      "state_label": "全部在线",         // 可缺省 str（整体状态胶囊的文字）
      "chips": [                        // 可缺省 / []：一行小胶囊
        {"label": "框架", "state": "on"},   // label str；state: on|off|unknown
        {"label": "NapCat", "state": "on"},
        {"label": "官方", "state": "on"}
      ],
      "note": ""                        // 可缺省 str（黄色提示）
    }
  ],
  "warn": "",                           // 可缺省 str（整卡警告行；有值必须画出来）
  "footer": "依星 · 自动生成"            // 可缺省 str
}
```

规则：
- `title` 必填非空；`rows` 与 `sections` **至少一个非空**（引擎的 `validate` 会拒绝两个都空的）。
- `rows` / `sections` 里只出现一种时，模板也正常出图；两种都有时都要画。
- `kind` 缺省按 `on` 推；`overall` / `state` 缺省按 `unknown` 处理。
- `chips` 数量不固定（0..6 都可能有）；窄的模板可以换行，但不能丢信息（超限见 §6）。
- `avatar` 可能是 `None`；不要假设它是路径。

### 3.2 `list` — 条目列表类

覆盖「模型列表」（旧 `utils.model_card.render_model_list`），也可用于点歌列表等
**标题 + 副标题 + 标签**的列表。

```jsonc
{
  "title": "模型列表",                  // 必填，非空 str
  "subtitle": "当前模型: 某某",          // 可缺省 str
  "items": [                            // 必填、非空数组
    {
      "title": "Gemini 2.5 Flash",      // 必填 str
      "subtitle": "gemini-2.5-flash",   // 可缺省 str（旧字段名 model）
      "tags": [                         // 可缺省 / []；标签带样式语义
        {"text": "当前", "kind": "success"}   // text str；kind 见下
      ],
      "muted": false                    // 可缺省 bool（true=这一行是禁用/变灰的）
    }
  ],
  "footer": "依星 · 自动生成"            // 可缺省 str
}
```

`tags[].kind` 只能是：`"success" | "info" | "muted" | "warn" | "accent"`；
缺省 `"muted"`。旧模型列表的映射参考：
「当前」→`success`、「识图」→`info`、「纯文本」→`muted`、「已关闭」→`warn`。

规则：
- `title` 必填；`items` 至少 1 条（允许很多条，见 §6 的溢出规则）。
- 每条 `title` 必填；`subtitle` 可缺省；`tags` 可以为 0..4 个。
- `muted` 行仍要显示，只是整体变淡（不要丢掉）。

### 3.3 其它已开放 / 已规划的用途

2026-12-27：`utils/ui_card` 引擎（Canvas / registry / validate / render / send_card）
已落地，`status` / `list` / `content` / `profile` / `ranking` / `notice` 六种用途的
validator 与默认模板已接：`status` / `list` 是 `classic`（旧白卡版式的新 `Canvas`
实现），`content` / `profile` / `ranking` / `notice` 是 `soft`。
旧 `utils.status_card` / `utils.model_card` 已改成薄兼容包装，底层走这里的
`status` / `list` + `classic`；`group_status` / `instance_status` / `pseudo_persona`
调用方没有改。P1 四种用途的完整数据契约与来源见
[UI_CARD_PURPOSE_REQUIREMENTS.md](UI_CARD_PURPOSE_REQUIREMENTS.md)：
- 已开放：`status`、`list`、`content`（内容/媒体预览）、`profile`（人物/关系/个人数据）、
  `ranking`（排行榜）、`notice`（告警/通知/公告）；
- **未开放**：`help`（命令帮助）、`stat`（指标/日报）、`progress`（进度/步骤）——
  不要自行创建它们的模板目录或发明新 purpose。

（底层 `Canvas` 仍然可以被插件用来画任意自定义图。）

---

## 4. 模板文件契约（明确到字段）

```python
# utils/ui_card/templates/status/<name>.py
from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec


def draw(data: dict) -> Canvas:
    ...
    return canvas


TEMPLATE = TemplateSpec(
    purpose="status",                 # 必须是 §3 中已登记的 purpose
    name="<name>",                    # ^[a-z][a-z0-9_]{1,23}$；必须 == 文件名（不含 .py）
                                      # 不能叫 "classic"（保留给基线）
    display_name="现代状态卡",         # 2–16 个字符；设置页下拉显示
    description="一句话说明版式特点。",  # 1–80 字符
    version="1.0.0",                  # 语义化 x.y.z
    is_default=True,                  # 每个 purpose 有且只有一个默认为 True（见下）
    sample_data={...},                # 必须是该 purpose 的合法数据（见 §3 / §7）
    draw=draw,
)
```

- `TEMPLATE.name` 必须与文件名一致；`purpose` 必须与目录名一致。
- **每个 purpose 必须有且只有一个 `is_default=True` 的模板**：`status` / `list` 的默认是
  `classic`；`content` / `profile` / `ranking` / `notice` 目前默认是 `soft`。
  新增非默认模板时写 `is_default=False`，且不能碰已有的默认模板。
- `TemplateSpec` 的字段以 `registry.py` 的实现为准；多写/少写都会导致注册失败。
- `draw` 只能返回 `Canvas`，不能返回 bytes / path / PIL Image。
- 画布宽度固定 **750px**；高度由模板自己决定：
  - 返回前 `Canvas(width=750, height=H)`，`H` 必须是 `240 ≤ H ≤ 4096` 的 int；
  - 固定高度版式（如 `classic`）用 1000；自适应版式按内容算；
  - 别把高度设成 0、负数、float 或超过 4096。

---

## 5. Canvas API v1（模板唯一绘图接口）

`canvas.py` 应该提供下面这些方法；模板**只能**用它们（不要 `from PIL import ...`）。
坐标系：左上角原点 `(0,0)`，单位 px，y 向下。颜色是
`"#rrggbb"` 或 `"#rrggbbaa"`（`None` = 不画）。

```python
class Canvas:
    width: int
    height: int

    def __init__(self, width: int = 750, height: int = 1000) -> None:
        """RGBA 画布，初始透明。在 (0,0,width-1,height-1) 画整卡圆角矩形。"""

    def rounded_rect(self, x: float, y: float, w: float, h: float, *,
                     radius: float = 0,
                     fill: str | None = None,
                     outline: str | None = None,
                     outline_width: int = 1) -> None: ...

    def rect(self, x: float, y: float, w: float, h: float, *,
             fill: str | None = None) -> None: ...

    def line(self, x1: float, y1: float, x2: float, y2: float, *,
             color: str = "#eef1f6", width: int = 1) -> None: ...

    def text(self, x: float, y: float, text: str, *,
             size: int = 18, bold: bool = False,
             color: str = "#1b2432",
             anchor: str = "la",
             max_width: int | None = None,   # 超过就自动换行
             max_lines: int = 1,             # 超过行数末尾加 ellipsis
             line_height: float = 1.35,
             ellipsis: str = "…") -> tuple[int, int]:
        """画文字并返回实际占用 (宽, 高)。"""

    def measure_text(self, text: str, *, size: int = 18,
                     bold: bool = False,
                     max_width: int | None = None) -> tuple[int, int]:
        """测宽高（不画）；排版前算高度用。"""

    def pill(self, x: float, y: float, text: str, *,
             size: int = 14, fg: str = "#64748b", bg: str = "#f1f5f9",
             pad_x: int = 11, height: int = 28) -> tuple[int, int]:
        """画一颗胶囊（文字+背景），(x,y) 是左上角；返回实际 (宽, 高)。"""

    def image(self, source, x: float, y: float, w: float, h: float, *,
              radius: float = 0, mode: str = "cover") -> bool:
        """source 是本地路径(str/Path) 或 bytes；cover=裁切填满，contain=留白等比。
        radius=0 直角，radius=min(w,h)/2 为圆形。失败不抛异常、返回 False。"""

    def save_png(self, out_path=None) -> bytes:
        """返回 PNG bytes；给了 out_path 就顺便写到这个路径。
        正常由主程序的 registry/引擎调用；模板里不要自己写文件。"""
```

约定：
- `anchor` 用 Pillow 语义：`"la"` 左上（默认）、`"ma"` 中上、`"ra"` 右上、
  `"lm"` 左中、`"mm"` 正中、`"rm"` 右中、`"lb"/"mb"/"rb"` 左下等。
  （`la` 的纵向锚点按 ascender 对齐，和现有卡片代码一致。）
- `text(..., max_width=某宽度)` 必须在 `Canvas` 内部完成**换行 + 末行截断加省略号**，
  模板不要自己逐字 `slice` 去猜宽度（可先用 `measure_text` 算整体高度）。
- `pill` / `text` 的宽高返回给模板继续排版（比如同一行放多颗 `pill`；
  从右往左放时用返回的宽算 x）。
- 默认字体固定是 `assets/fonts/HanaSC-Regular.ttf` / `HanaSC-Bold.ttf`，
  字体自带中英文，**不含 emoji**。不要把 emoji 作为版式的一部分（旧卡里的
  🟢 之类只用于纯文本降级，不画进图）。`bold=True` 用粗体字重。
- 字号最小 14px，正文建议 18–22，标题 28–34。不要用小于 14 的字体硬塞。
- `Canvas` 的字体加载缓存等由主程序保证线程安全；模板不要建模块级可变状态。
- **不要**直接调 `Canvas` 之外的 PIL 对象（不暴露 `ImageDraw`；不要 `canvas.img`）。
- `Canvas.image` 不会下载网络 URL；`avatar` 拿到的就是本地路径或 bytes。
- 模板里一般不需要调用 `save_png`（引擎会调用）；只有自测时才用。

---

## 6. 版式与内容硬要求

这些会被人工/自动审查；任意用途的任一模板都要满足：

1. **画布**：750 宽；整卡圆角矩形铺满（例如 `rounded_rect(0,0,749,H-1,radius=28,
   fill="#ffffff", outline="#e6ebf3", outline_width=2)`）；四角透明；
   留出外圈安全边距（建议 ≥ 40px，旧卡 `PAD=44`）。不得让任何像素画到画布外。
2. **信息完整**：`status` 要能看到 `title`、`subtitle`、每一条 `rows`
   （name + on/off 状态；有 `label` 就显示；`indent` 要体现缩进）、
   每个 `sections` 的 name/sub/overall/state_label/chips/note（有值才显示）、
   `warn` 有值必须显示、`footer` 有值显示。
   `list` 要能看到 `title`、`subtitle`、每条 `item` 的 title/subtitle/tags/muted 状态、`footer`。
3. **状态配色**：`on`/success 绿、`off`/danger 红、`unknown` 灰、`mode`/accent 紫、
   `info` 蓝、`warn` 琥珀。新旧模板都可以自己定色值，但语义色不要混
   （例如“关闭”别用绿色）。参考色见 §11。
4. **文本不溢出**：所有文字必须在自己的块内；超长一律用 `Canvas.text(..., max_width=...,
   max_lines=...)` 的省略号截断；**不能重叠**、不能被画布切掉一半字。
   “能显示完整就完整，不能就省略号”，不许把文字缩到 12px 以下硬塞。
5. **列表很多时**：`rows` / `sections` / `items` 都可能 1 到几十条。
   - 任何数量都不能抛异常、不能越界。
   - 自适应高度的模板：可以随条数变高，但 `height ≤ 4096`；
     超出上限时只画能放下的前 N 条，末尾用一条汇总
     （例如 `… 还有 12 项未显示`）明确告知，不能悄悄丢。
   - 固定高度模板（`classic`）：允许压缩行高/字号，但最小字号 14；
     放不下时同样要显示汇总行，不能把最后一行画到边界外。
   - 0 条不是合法 `status`（由 validate 拦），但模板仍应防御性处理空 list。
6. **单行 vs 换行**：`title` / `subtitle` / 行名 / 标签默认单行省略；
   `warn` / `note` 可以 1–2 行；`note` 可长文本（最多两行后省略）。
7. **确定性**：相同 `data` 两次 `draw` 必须产出相同像素。不能用 `time`、
   `random`、`hash()` 做样式/布局；不能依赖环境/本地时间（时间由 `subtitle` 传进来）。
8. **性能**：单张卡片渲染目标 < 200ms（本机）；不要做 O(n²) 文本测量、
   不要 sleep、不要联网；不要启动线程/进程。
9. **安全**：不 `eval/exec`、不写文件、不读文件（`Canvas.image` 的本地图片除外）、
   不 import os / subprocess / socket / requests。
10. **不硬编码具体账号内容**：`sample_data` 里不要放真实 QQ、真实 cookie、token 等。

### 6.1 好卡片自检（写模板前先过一遍）

取自上轮设计调研的 Lark Card Style Guide（P0–P7）的简化版，验收时按这个看：

- **2 秒读懂**：一瞥能看出「这是什么 + 最重要的信息 + 要不要操作/状态如何」；
  只保留必须的信息，不要为装饰加没用的字。
- **唯一焦点**：一张卡只有一个最强焦点（最大字号/最重颜色/最醒目的块），
  其余是支撑信息；标题 > 正文 > 辅助信息至少差一档字号或粗细。
- **分组**：同主题进同一容器/块，不同主题靠留白/底色/块边界区分，
  不要一路横线平铺成“流水账”。
- **复杂度适中**：视觉块 2–5 个、主色系 ≤3 个（不含灰白黑）、不堆组件。
- **语义一致**：绿=开启/成功、红=关闭/失败、灰=未知/次要、紫=强调、蓝=信息、
  琥珀=警告；同色始终同义，不要乱用。
- **对齐与间距**：间距用一套档位（4/8/12/16/24/32），同类元素左右对齐；
  不出现忽大忽小的散落边距。
- **克制**：告警/状态/严肃场景不用花哨装饰；可用背景渐变、半透明卡片、
  大圆角、Bento 网格这类“有质感但不抢信息”的手法。

---

## 7. `sample_data` 与自测清单

- `TEMPLATE.sample_data` 必须是 §3 的合法 dict，能通过 `ui_card.validate(purpose, sample_data)`。
- 它同时是设置页「渲染预览」和投稿页展示用的示例；请写**好看、覆盖所有字段/状态**的示例。
- `sample_data` 必须可 JSON 序列化：**不要放 bytes**；`avatar` 留 `None`。
- 下面这些情况必须自己确认过（用临时数据直接调 `draw` + `Canvas.save_png`）：
  - 最小合法数据（status: 仅 title + 1 条 rows 或 1 条 sections；list: title + 1 条 item）；
  - 1 条、10 条、30 条 rows/sections/items；`rows` 和 `sections` 同时都有；
  - 超长中文/英文标题（100+ 字）、超长 label、超长 note/warn；
  - 所有 `kind`（on/off/mode）、所有 `overall`/`state`（on/off/unknown）、
    所有 `tag.kind`（success/info/muted/warn/accent）；
  - `avatar=None`、能加载的本地图片（PNG/JPG，竖图/横图）、坏路径；
  - 空 `chips`、0 个 `tags`、`muted=True` 的行；
  - 输出 PNG 可被 PIL 打开，宽=750，高在 240..4096。
- 不得包装 `try: ... except: pass` 把错误吞掉；数据契约由主程序 validate 保证，
  模板只需容忍“可选字段缺失 / 空列表 / 极端长度”。

---

## 8. 主程序侧（不需要模板作者实现，供对齐）

- 注册表按目录扫描 `templates/<purpose>/<name>.py`，读取模块的 `TEMPLATE`；
  重名、name/文件名不一致、purpose 不匹配、sample 非法、重复 default 都要报错拒绝注册。
- 配置键：实例 `config.json`：
  ```json
  "UI_CARD_TEMPLATES": {"status": "compact", "list": "classic"}
  ```
  每次 `render` 现读；单次调用 `template=` 优先；无配置取该用途 `is_default=True` 的
  模板（status/list 是 `classic`，content/profile/ranking/notice 是 `soft`）；
  未知模板/未知 purpose 报 `ValueError`（`send_card` 有 `fallback_text` 就发文本）。
- 设置页「渲染」tab：按用途列模板 `display_name` 供选择（写 `UI_CARD_TEMPLATES`），
  用每个 `TEMPLATE.sample_data` 渲出各模板的示例图（`/api/bot/<n>/ui-cards/...`）。
- `classic` 基线的任务是把旧 `status_card.render_status` /
  `render_instance_status` / `model_card.render_model_list` 的版式搬进同一套
  `Canvas` 接口，保持旧函数签名与外观（由主程序这边另行实现/核对）。
- 发送：`send_card` 负责 base64、`send_message`、错误 → `fallback_text`，模板不参与。

---

## 9. 投稿 / 审核（后续独立网页的要求，供产品/实现方参考）

模板作者按本规范写好的文件，未来应能通过一个独立网页提交；**不在本次范围**，
但格式要求现在就定下来：

- 提交物：模板 `.py` 源文件 + 元数据（purpose/name/display_name/description/
  version/author）+ `sample_data` 渲染出的预览图（由平台自动渲染，作者不传图）。
- 网页应展示：用途分类、模板名称/描述/作者/版本、预览图、源码、示例数据。
- 提交后先由服务端做**沙盒**校验与渲染预览（独立进程/容器，禁止网络与写主目录）；
  人工审核通过后才合入 `utils/ui_card/templates/<purpose>/<name>.py`。
  **未审核的用户提交模板绝不能直接在 bot 主进程 import。**
- 审核项至少包括：§4/§5/§6 的硬规则；import 白名单；sample 是否合法；
  渲染耗时/高度/溢出；是否含真实账户信息或密钥；是否和现有模板重名/抄袭；
  许可证/原创声明。
- 同 `name` 更新要求 `version` 递增且说明变更；旧版仍保留为可回退的 `classic` 基线
  或由维护者决定是否下线。
- 投稿网页/审核后台的外观与面板一致即可，不要求先做。

---

## 10. 可直接粘给 GPT 的作业提示词

把本文件全文（或至少 §1–§7、§11）粘给 GPT，再在后面加：

```
请严格按照上面的《NestBot UI 卡片模板编写规范 v1》执行。

你要写的是：purpose = "status" 的两套新模板（name 自拟，须符合正则，
不能改 classic）。两套版式要有明显差异，风格先给一个可迭代的第一版。
只输出两个完整的 .py 文件内容，文件路径分别是
utils/ui_card/templates/status/<name>.py。
不得修改 Canvas API / TemplateSpec / 主程序其他文件；不要发明新的 purpose 或字段。
每个模板都要有能覆盖 rows 和 sections 的 sample_data。

每份文件开头用三行注释说明版式特点；最后给出一个 5 行以内的自测说明
（用的是什么数据来测溢出/空值）。
```

（如果你先只想验证一套，把“两套”删掉即可；purpose 也可以换成 `list`。）

---

## 11. 参考配色与版式 token（非强制，供新模板起步）

旧 `status_card.py` 的实际色值：

| 语义 | 色值 |
|---|---|
| 主文字 | `#1b2432` |
| 次文字 | `#5d6b7c` |
| 弱文字 | `#8b97a6` |
| 分隔线 | `#eef1f6` / `#f4f6fa` |
| 卡片底 | `#ffffff` |
| 卡片描边 | `#e6ebf3` |
| 成功（on） | `#22c55e` / 字 `#15803d` / 底 `#e9f8f0` |
| 危险（off） | `#ef4444` / 字 `#b91c1c` / 底 `#fdecec` |
| 未知 | `#94a3b8` / 底 `#f2f4f8` |
| 强调（mode/accent） | `#8b5cf6` / 底 `#f3ecff` |
| 信息（info） | `#2563eb` / 底 `#eaf1ff` |
| 警告 | `#b45309` / 底 `#fdf3e6` |

旧版尺寸参考：宽 750、高 1000、外圈圆角 28、外边距 44、内容左右 44、
标题 30–32px 粗体、副标题 16–17px、行名 22–26px、小字 14–15px、开关高 40、胶囊高 28。

新模板不必照抄：只要守住 §6 的硬规则，颜色/间距/版式可以自由设计
（这就是“新样式可以继续优化”的部分）。
