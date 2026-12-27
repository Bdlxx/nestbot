# NestBot UI 卡片用途规划与数据契约（草案）

> 配套：[UI_CARD_TEMPLATE_SPEC.md](UI_CARD_TEMPLATE_SPEC.md) 规定了 v1 已开放的
> `status` / `list` 两个用途 + 模板契约 + Canvas API + 好卡片 P0–P7。
> 本文补 **其它可能会用到的用途**：先给出候选与优先级，再逐个写 data 契约、
> 视觉要求和来源场景。**2026-12-27：`utils/ui_card` 引擎已实现**（Canvas / registry /
> validate / render / send_card），P1 的 `content` / `profile` / `ranking` / `notice`
> 已各有一个默认模板 `soft`（在 `utils/ui_card/templates/`）；`status` / `list` 的
> `classic` 模板也已有，旧 `status_card` / `model_card` 已改成薄兼容包装、底层走
> `ui_card`（旧调用方无需修改）。
> [docs/ui_card_mockups/p1](ui_card_mockups/p1/) 保留离线预览脚本与样张。

---

## 0. 结论：先推哪些

| 用途 purpose | 中文 | 优先级 | 一句话理由 / 现成来源 |
|---|---|---|---|
| `status` | 状态卡 | 已定（P0） | 已有 `#状态` / `#在线状态`；见模板规范 §3.1 |
| `list` | 列表卡 | 已定（P0） | 已有模型列表 / 点歌列表 / 命令帮助；见模板规范 §3.2 |
| `content` | 内容/媒体预览卡 | **P1** | 视频解析、B站动态/开播、JM 详情、歌曲卡片都有标题+封面+作者+正文 |
| `profile` | 人物/关系/数据卡 | **P1** | 词库签到/好感度/昵称、结婚对象、AI 用户记忆都有“关于某个人”的数据 |
| `ranking` | 排行榜卡 | **P1** | 词库 `签到排行` 就是现成榜单（序号 + 姓名 + 次数） |
| `notice` | 告警/通知/公告卡 | **P1** | 错误转发给主人、解析失败、系统通知，现在都是长文字 |
| `help` | 命令帮助卡 | P2 | 每个插件的 `用法` 都是「触发词 + 说明」的表；比裸文字好读 |
| `stat` | 指标/日报卡 | P2 | token 用量、消息统计、每日汇总；目前还没有现成数据源 |
| `progress` | 进度/步骤卡 | P2 | JM 下载、视频解析、批量任务；需要消息可编辑才好玩 |

**P1 四个（content / profile / ranking / notice）就是下一步最该做的**：
现在每个插件都有现成数据，能直接减少长文字刷屏，而且模板能跨插件复用。

**明确先不做**：`gallery`（多图用 `content.images` 够了）、`table`（`list`/`stat` 覆盖）、
`chart`（没有数据源，且 PIL 画图表成本高）、`qrcode`（二维码是原图不是卡片）、
`poll`/`form`（图片卡是静态的，不能交互；需要按钮/回调走 QQ 官方 markdown 卡）。

---

## 1. 通用约定（新用途都适用）

- 目标校验规则：数据是普通 dict；缺必填字段、已提供字段类型错误、枚举或数量越界均报
  `ValueError`（指出字段路径，如 `entries[2].rank`）；未知字段忽略。
  标题、名称、标签及条目文本必填时去空白后不能为空。可选文本默认 `""`，数组默认 `[]`，
  布尔默认 `false`；仅显式标注可空的字段接受 `null`。
- `Tag` 统一形状：`{"text": str, "kind": "success" | "info" | "muted" | "warn" | "accent"}`
  （`kind` 可缺省 = `"muted"`）。同 `list.tags`。
- `ImageSource` = 本地绝对路径 `str` / `bytes`(PNG/JPG) / `None`。
  **不接受网络 URL 或素材引用**；调用方传可信本地图片或已下载的字节，
  不直接使用聊天输入作为路径。`utils.api.upload_media` 是上传接口，不是图片下载器。
  缺省/加载失败由模板画兜底（占位符/首字），不能抛异常。
- 所有字符串字段都要容忍超长；模板用 `Canvas.text(..., max_width, max_lines, ellipsis="…")`
  截断，不可越界、不可重叠（硬规则见模板规范 §6）。
- 所有用途的模板仍然遵守：750 宽、PIL 直绘、纯函数、确定性、不联网、不写文件、
  不改输入 data、不读 config、不 `import PIL`（只用 Canvas）。
- 图片卡是**静态只读**的：不能放可点击按钮/表单/回调；需要交互的（官方 markdown 按钮、
  QQ 音乐 Ark 卡片）继续走原来的路径，不放进这些用途。
- 颜色语义：绿=成功/开启、红=失败/关闭/错误、琥珀=警告、蓝=信息、紫=强调、灰=未知/次要。
  一张卡主色系 ≤3（详见模板规范 §6.1）。

### 1.1 P1 边界与验收

以下数量为本稿建议的单卡输入上限；超限由调用方分页或摘要，不能指望模板代替校验。
`value` 是非空字符串、整数或有限浮点数（不含布尔），`0` 必须展示，`unit` 为可选字符串。

| 用途 | 必填与嵌套约束 | 数量与展示 |
|---|---|---|
| content | `title`；有 `author` 时必填 `name`；每个 Tag 必填 `text` | tags 0–6，images 0–6；无封面时角标独立展示 |
| profile | `title`；metrics、fields 每项必填 `label`、`value`；指标 tone 同 §7 | badges 0–6，metrics 0–4，fields 0–8 |
| ranking | `title`、`entries`；每行必填正整数 `rank`、`name`、`value`，`highlight` 为布尔 | 1–30 行；按输入顺序保留并列名次，按 rank 而非数组下标强调前三名 |
| notice | `title`、`tone`；items 每项为非空字符串 | 0–12 项，逐项显示；调用方先脱敏，不传凭据、原始堆栈或私人消息 |

离线验收：在仓库根目录用带 Pillow 的 Python 运行 `python docs/ui_card_mockups/p1/preview.py`。
预览器仅模拟模板用到的 Canvas 子集，示例图见
[带封面](ui_card_mockups/p1/content_cover.png) · [无封面](ui_card_mockups/p1/content.png) · [资料](ui_card_mockups/p1/profile.png) ·
[排行](ui_card_mockups/p1/ranking.png) · [通知](ui_card_mockups/p1/notice.png)。
正式接入前须在真实 Canvas 上重测，确保样例通过校验，非法输入被拒绝，预览与发送一致。

---

## 2. `content` — 内容 / 媒体预览卡（P1）

**覆盖**：视频解析结果（视频/图文/文章）、B站动态与开播推送、JM 本子详情、歌曲详情、
词条查询结果。现有 `utils.model_card` 的“列表”不在此列（那是 `list`）。

```jsonc
{
  "title": "《某视频标题》",             // 必填，非空 str
  "subtitle": "B站 · 12-27 09:30",     // 可缺省：来源 / 时间 / 作者补充
  "author": {                           // 可缺省 / null
    "name": "某某 UP",                   // 必填（有 author 时）
    "subtitle": "UP主 · 粉丝 1.2万",      // 可缺省
    "avatar": null                      // ImageSource | null
  },
  "cover": null,                        // ImageSource | null：主图/封面（16:9 最理想）
  "cover_badge": "02:31",               // 可缺省：封面角标（时长 / 直播中 / 集数）
  "tags": [                             // 可缺省 / []：平台、分区、统计等
    {"text": "B站", "kind": "info"},
    {"text": "已开播", "kind": "warn"}
  ],
  "body": "正文摘要，最多展示 2–3 行……",  // 可缺省；可含 \n，模板必须截断
  "images": [],                         // 可缺省 / []：多图（0–6 张）
  "footer": "依星 · 自动生成"            // 可缺省
}
```

**模板要求**
- 上面所有有值字段都要可见：`title` 必须最醒目；有作者时显示姓名和头像（缺图用首字），无作者省略该区；
  `cover` 有图时要作为主视觉（`cover_badge` 压在封面角上）；
  `tags` 全部显示（放不下可换行/截断，但不能静默丢完）；
  `body` 最多 2–3 行后省略；`images` 有值时要展示（至少前 3 张缩略图）；
  `footer` 显示。
- 有 `cover` 时图上的文字不能压住关键内容；没有 `cover` 时版式不能塌（用纯文字/图标构图）。
- `images` 和 `cover` 同时存在：cover 主图、images 缩略图；只有 images 时可取第一张当主图。
- 长标题≤1 行省略，正文≤3 行；不因 `author`/`cover` 为空而报错。

**典型数据来源（现状）**
- `video_parser_core/sender.py::_build_markdown_card` 里已有：title、author.name、
  cover+尺寸、duration（封面角标）、platform、tags、desc、url。
- haruka 的 `_markdown_push`：headline、meta、body、images、url、parse token。
- JM 详情：title、authors、tags、page_count、episode_count。
- music `_make_ark` 的歌曲数据：歌名、歌手、封面、时长、平台。

**sample_data 建议**：一条 B站视频（有封面/作者/时长/标签）+ 一条纯文字动态（无封面）。
**验收自检**：无 cover、无 author、空 body、超长 body、0/1/6 张 images、无 tags。

---

## 3. `profile` — 人物 / 关系 / 个人数据卡（P1）

**覆盖**：词库的签到/好感度/昵称、`我的对象`、AI 对话的“关于你的记忆”、
以后可能的 QQ 资料/群成员卡。**单个人的资料聚合**，不是排行榜。

```jsonc
{
  "title": "小明",                       // 必填：显示名 / 昵称
  "subtitle": "QQ 123456 · 群友",        // 可缺省 str
  "avatar": null,                       // ImageSource | null
  "badges": [                           // 可缺省 / []：身份标签
    {"text": "管理员", "kind": "accent"}
  ],
  "metrics": [                          // 可缺省 / []：0–4 个大数字（最多 4 个）
    {"label": "好感度", "value": "128", "unit": "", "tone": "accent"},
    {"label": "连续签到", "value": 7, "unit": "天", "tone": "success"}
  ],
  "fields": [                           // 可缺省 / []：小字 key-value
    {"label": "昵称", "value": "小明"},
    {"label": "对象", "value": "小红（654321）"}
  ],
  "footer": "依星 · 自动生成"
}
```

**模板要求**
- `title` + `avatar`（缺则占位）+ 全部 `badges` 必须显示；`metrics` 是大数字焦点区，
  每个 label / value / unit 都要显示，1–4 个时都排得下；
  `fields` 每行 label:value，左右对齐；`footer` 显示。
- `value` 允许 str / int / float；模板转成 str 展示，不自己换算。
- `fields` 可能比较多（最多 ~8 行），模板要处理溢出（截断/省略）。
- `avatar` 为空用首字/圆形占位；`badges` 太长就换行或省略。
- 如果 `metrics` 为空，主体改为 `fields` 的卡片，不做空白大数字块。

**典型数据来源**
- wordlib：user_data（好感度 favor、昵称）、sign_data（签到 total）→ metrics+fields。
- marry：`我的对象` / 结婚结果 → title=主人，fields 里「对象」+ 结婚天数（若调用方有）。
- pseudo：get_user_memories → fields 或 badges（**记忆内容可能长，不建议塞 profile**，
  更适合 `list`/`content` 另议）。

**sample_data**：一个群成员（头像 null、2 个 badges、2 个 metrics、2 个 fields）。
**验收自检**：无 avatar、无 badges、0/1/4 metrics、8 个 fields、长昵称、value 是数字类型。

---

## 4. `ranking` — 排行榜卡（P1）

**覆盖**：词库「签到排行」、以后的活跃度/发言/好感度榜。现成来源明确。

```jsonc
{
  "title": "签到排行榜",                 // 必填
  "subtitle": "前 10 名 · 2026-12-27",  // 可缺省
  "entries": [                          // 必填、非空；由调用方按 rank 排好
    {"rank": 1, "name": "小明", "subtitle": "QQ 123456",
     "avatar": null, "value": 15, "unit": "次", "highlight": true},
    {"rank": 2, "name": "小红", "subtitle": "", "avatar": null,
     "value": 12, "unit": "次", "highlight": false}
  ],
  "footer": "只统计签到次数"
}
```

**模板要求**
- `entries` 每条必须显示 rank / name / value(+unit)；subtitle、avatar 有则显示。
- 前 3 名或 `highlight=true` 的行给醒目样式，但不得隐藏/改变它们的值。
- `entries` 很多（最多 30 条）时：模板可只画前 N 条并显示“还有 M 条未显示”；
  固定高度模板可以紧凑排版，不能把第 N+1 行画到画布外。
- 名次与值右对齐；`value` 是 str/int/float 都支持。
- 不要用“长条太夸张”的图表——列表式排名最稳定、最通用。

**典型数据来源**：`.plugin-src/wordlib.py` 的 `_cmd_rank`（sign_data: total）；以后可加活跃榜。
**sample_data**：6 条（1–3 高亮，长短名字各一）。**验收自检**：1/10/30 条、超长名、value 数字/字符串、无 avatar。

---

## 5. `notice` — 告警 / 通知 / 公告卡（P1）

**覆盖**：解析失败/任务失败（video/jm/music）、pseudo `error_forward_to_master`、
系统公告、更新通知。**没有业务数据，只是把一段信息说清楚。**

```jsonc
{
  "tone": "warn",                      // 必填："info" | "success" | "warn" | "error"
  "title": "视频解析失败",              // 必填
  "subtitle": "来自 视频解析 · 12-27 10:00", // 可缺省
  "body": "未能获取视频直链：接口返回 412。",  // 可缺省，可换行
  "items": [                           // 可缺省 / []：要点列表
    "检查 Cookie 是否过期",
    "发送「B站登录」重新扫码"
  ],
  "footer": "依星 · 自动生成"
}
```

**模板要求**
- `tone` 必须决定颜色和图形符号（绿/蓝/黄/红），不能将 error 画成绿色；
  常见做法：左边色条 / 顶部色带 / 图标圆形章 + 大标题。
- `title` 最大最醒目；`body` 1–4 行后省略；`items` 每条必须显示，可加圆点/编号；
  `subtitle`/`footer` 可见。
- 没有任何图片也可成立；占位图/装饰不要抢过文字。
- `body` 与 `items` 都为空也要能画（只 title+footer 的极简通知）。
- 超长标题/body/items 同 §6 规则截断。

**典型数据来源**：`pseudo_persona` 的错误转发、`jm_downloader` 的 `msg_fail`/`msg_timeout`、
`video_parser` 的解析失败提示、启动/停止/更新通知。
**sample_data**：一条 warn（有 items）+ 一条 error（无 items）。
**验收自检**：4 种 tone、无 body/无 items、超长 items、连续多行 body。

---

## 6. `help` — 命令帮助 / 速查卡（P2）

**覆盖**：插件或主程序的 `#帮助`、用法提示；比一整段文本更易扫读。

```jsonc
{
  "title": "点歌帮助",                  // 必填
  "subtitle": "在群里直接发，不用 @ 机器人", // 可缺省
  "groups": [                           // 必填、非空
    {"heading": "点歌",
     "items": [{"command": "点歌 晴天", "description": "搜索歌曲"},
               {"command": "网易云点歌 晴天", "description": "指定平台搜索"}]},
    {"heading": "已选列表",
     "items": [{"command": "序号1 / 语音1 / 下载1", "description": "选歌、发语音、发文件"}]}
  ],
  "footer": "指令可在面板「配置 → 指令」里改"
}
```

**模板要求**
- 每个 group 的 heading 要清晰分组（底色/小标题/间距）；
  每条 item 的 command 用等宽/强调样式，description 次一级；两者都必须完整可读。
- 命令/说明都按列对齐；长命令可换行（≤2 行）并省略，不能压住说明。
- group 数量/条目数量多时：截断并显示“还有 N 条”或分两栏；不能越界。
- `groups` 必须非空，每组 `items` 至少一条；仅在绕过校验的试绘中允许退化为只画标题。

**来源**：各插件现有 `messages.usage`；wordlib 的 commands 帮助；主程序命令表。
**sample_data**：2 个 group、共 5 条（含一条超长命令）。**验收自检**：1/5/30 条、长命令、无 subtitle。

---

## 7. `stat` — 指标 / 日报卡（P2）

**覆盖**：以后想做的日报、token 用量、消息/活跃统计、费用。当前没有现成数据源，先定契约。

```jsonc
{
  "title": "今日概览",
  "subtitle": "2026-12-27 · 依星",
  "metrics": [                          // 必填、1–6 个
    {"label": "消息数", "value": 1280, "unit": "条", "tone": "accent",
     "delta": "+12%", "delta_dir": "up"},
    {"label": "调用成本", "value": "3.42", "unit": "元", "tone": "warn",
     "delta": "-5%", "delta_dir": "down"}
  ],
  "footer": "自动统计 · 每日 23:59"
}
```

- `value`: str / int / float；`unit` 可缺省；`delta` 可缺省；`delta_dir`: `"up"|"down"|"flat"|"none"`（默认 none）；`tone`: `accent|success|warn|danger|neutral`（默认 neutral）。
- 模板：metrics 放成等宽块（1–3 个大数字）；每个都必须能看到 label、value、unit，
  delta 有值时显示（箭头/文字 + 方向）；tone 决定颜色；主次层级清楚。>6 个由 validate 拒绝。
- 与 `profile.metrics` 的区别：`stat` 是全局/多指标看板，没有头像/身份/fields。

**来源（未来）**：`utils/model_card` 之外的 token 统计、群活跃日报、系统资源概览。

---

## 8. `progress` — 进度 / 步骤卡（P2）

**覆盖**：JM 下载、视频解析、批量任务；适合有“多步骤 + 成功/失败”的任务。
注意：图片卡不能编辑，只能当**当次快照**发；要动态进度需配消息编辑/重发。

```jsonc
{
  "title": "正在下载 JM 123456",
  "subtitle": "共 24 章",
  "percent": 42,              // 可缺省 / null = 不确定进度
  "steps": [                  // 可缺省 / []；每步一个状态
    {"label": "解析详情", "state": "done", "detail": ""},
    {"label": "下载图片", "state": "running", "detail": "第 10/24 章"},
    {"label": "合并 PDF", "state": "pending", "detail": ""}
  ],
  "footer": "依星 · 自动生成"
}
```
- `percent` 只能是 0–100 或 null；`steps[].state`: `pending|running|done|failed`（默认 pending）。
- validate：`percent` 与 `steps` 至少有一个非空。
- 模板：有 percent 要画进度条和数字；steps 每步要能区分四态（图形/颜色/文字），
  detail 有值显示；全部 steps 按顺序展示；很多 steps 时允许只显示当前+相邻并汇总
  “还有 N 步”；不能崩溃。
- 来源：JM `_start_task` 与 worker 进度、视频解析 pending 流程。

---

## 9. 与现有插件输出的映射（建议，不强制本轮改）

| 来源 | 现在的输出 | 建议 purpose | 优先级 |
|---|---|---|---|
| 主程序 `#状态` | PIL 图 | `status` | 待迁移至 classic |
| 主程序 `#在线状态` | PIL 图 | `status` | 待迁移至 classic |
| pseudo `模型列表` | PIL 图 | `list` | 待迁移至 classic |
| music `点歌列表` | QQ 官方 markdown / 文本 | `list` | 可直接换 |
| wordlib `签到排行` | 文字 | `ranking` | P1 |
| wordlib 签到/好感度/昵称 | 文字 | `profile` | P1 |
| marry `我的对象` / 结果 | markdown / 文字 | `profile` | P1 |
| video_parser 解析结果 | 官方 markdown / 自动发视频 | `content` | P1 |
| haruka 动态/开播推送 | 官方 markdown / 文本 | `content` | P1 |
| jm `详情` | 文字 | `content` | P1 |
| music 歌曲详情 | QQ Ark 卡 / 文本 | `content` | P1 |
| pseudo 错误转主人 / 任务失败 | 文字 | `notice` | P1 |
| jm / video 失败提示 | 文字 | `notice` | P1 |
| 各插件 `用法` / `#帮助` | 文字 | `help` | P2 |
| 统计/日报 | 目前无 | `stat` | P2 |
| JM/视频下载进度 | 文字/无 | `progress` | P2 |

> 说明：`marry` 的结婚卡片现在是 QQ 官方 markdown + 按钮（有交互），**不要**硬换成图片卡；
> 图片卡只用于“我的对象”这种纯展示结果。同理 QQ 音乐 Ark 卡、`B站登录` 等交互流程保持原样。

---

## 10. 建议实施顺序

1. 实现 v1 引擎及 P1 校验后，将 `p1/<purpose>/soft.py` 迁入 `utils/ui_card/templates/<purpose>/`；
   `soft` 设为这四个用途的默认模板（`is_default=True`），不将预览器带入运行时；
2. 先试点 `wordlib 签到排行`（ranking），再评估 `video 解析结果`（content）的纯展示分支；
   看实际群里的可读性和截图效果，再决定给这几个用途加新样式；
3. `help` / `stat` / `progress` 等有真实需求再加；
4. 验证设置页、预览页和 `UI_CARD_TEMPLATES` 能发现并切换新模板，失败时保留原输出。

> 总原则：**用途 = 数据形状 + 语义；模板 = 该用途下的一套装帧。**
> 不要为了一个插件把模板和 purpose 绑死；也不要为了“看起来万能”把字段堆进 `status`。
