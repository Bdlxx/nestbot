# nestbot 版本定义守则

> 版本：v1.0
> 状态：生效（**待对齐**，见文末附 A–D）
> 适用范围：nestbot 主仓库、插件仓库、三发行产物（onebot / official / all）
> 约束力：本守则中的「必须」「禁止」为强制条款，违反者 PR 不予合入

---

## 第一章 总则

### 1.1 版本号的本质

版本号是对外承诺，不是构建流水号。

- 版本号一经发布，即代表一组明确的行为契约。
- 版本号不随 commit、不随 PR、不随构建自动递增。
- 只有「有对外意义的变更」且「决定发版」时，才占用正式版本号。

### 1.2 版本号格式

必须使用语义化版本：`MAJOR.MINOR.PATCH`。

预发布版本必须使用标准后缀：

```text
MAJOR.MINOR.PATCH-alpha.N
MAJOR.MINOR.PATCH-beta.N
MAJOR.MINOR.PATCH-rc.N
MAJOR.MINOR.PATCH.devN
```

禁止使用以下格式：

```text
❌ 0.4.0-onebot
❌ 0.4.0.official
❌ 0.4.0-all
❌ 0.4.0_onebot
❌ 0.4.0-beta-official
```

产物名、协议名、平台名一律不得出现在版本号中。

### 1.3 三产物共用版本序列

nestbot 三个发行产物（onebot / official / all）必须共用同一条版本序列。

禁止出现：

```text
❌ onebot 0.4.0 / official 0.2.0
❌ 三条独立版本线
❌ 三个独立 PyPI 包
```

必须做到：

```text
✅ nestbot==0.4.0 是唯一版本
✅ [onebot] / [qq-official] / [all] 只是同一版本的三种安装视图
```

---

## 第二章 版本位语义定义

### 2.1 MAJOR（主版本号）

MAJOR 位递增，当且仅当发生破坏性变更。

破坏性变更的定义（满足任一即为破坏性）：

- 用户升级后必须修改配置文件才能启动
- 用户升级后必须修改插件代码才能运行
- 公开 API 的方法签名发生不兼容变化
- 公开 API 的方法被移除
- 配置字段被删除或重命名
- 插件 SDK 的接口契约发生不兼容变化
- 默认行为发生用户可感知的不兼容变化

MAJOR 递增时，MINOR 与 PATCH 必须归零。

```text
1.4.3 → 2.0.0
```

### 2.2 MINOR（次版本号）

MINOR 位递增，当且仅当新增功能且向后兼容。

新增功能的定义（满足任一即为新增功能）：

- 新增配置项（可选，不影响旧配置）
- 新增插件 SDK 方法（可选，不影响旧插件）
- 新增命令
- 新增协议 adapter
- 新增能力（capabilities）
- 新增可选依赖组（extras）
- 配置项默认值变化（行为变化但兼容）

MINOR 递增时，PATCH 必须归零。

```text
1.4.3 → 1.5.0
```

### 2.3 PATCH（修订号）

PATCH 位递增，当且仅当只修 bug 且不改变行为语义。

只修 bug 的定义（满足全部）：

- 输入输出契约不变
- 配置格式不变
- 插件 SDK 不变
- 只是「原来错的现在对了」
- 用户无需任何迁移动作

PATCH 递增时，不得包含新增功能。

```text
1.4.3 → 1.4.4
```

### 2.4 边界裁决规则

当改动归属存在争议时，按以下规则裁决：

| 改动内容 | 版本位 |
|---|---|
| 新增可选配置项 | MINOR |
| 修改配置项默认值 | MINOR |
| 删除配置项 | MAJOR |
| 重命名配置字段 | MAJOR |
| 插件 SDK 新增可选方法 | MINOR |
| 插件 SDK 修改方法签名 | MAJOR |
| 插件 SDK 移除方法 | MAJOR |
| 新增协议 adapter | MINOR |
| 修复崩溃 | PATCH |
| 修复逻辑错误 | PATCH |
| 修改日志文案 | 不发版 |
| 修改注释 | 不发版 |
| 内部重构（对外无变化） | 不发版 |
| 修改 CI 配置 | 不发版 |
| 修改文档 | 不发版 |
| 依赖版本升级（无 API 变化） | PATCH |
| 依赖版本升级（有 API 变化） | 视影响定 MINOR 或 MAJOR |
| 安全漏洞修复 | PATCH（紧急可跳过 MINOR） |

裁决原则：**拿不准时，往高位判。** 宁可多一个 MINOR，不可漏一个 MAJOR。

---

## 第三章 发布节奏

### 3.1 日常改动不占用正式版本号

每个 commit、每个 PR 合入，只产出 `dev` 版本或 CI 构建产物。

```text
0.4.0            # 上一个正式版
0.4.1.dev1       # 开发中的第 1 次构建
0.4.1.dev2       # 开发中的第 2 次构建
0.4.1.dev3       # 开发中的第 3 次构建
...
0.4.1            # 攒够了，正式发布
```

dev 版本规则：

- dev 版本号由 CI 自动生成，不手工指定
- dev 版本只用于内部测试和 `pip install --pre`
- dev 版本不进 Release 页
- dev 版本不推 Docker 浮动 tag（只推 `dev` tag）

### 3.2 正式版本号的占用条件

只有满足以下任一条件，才允许占用正式版本号并发版：

| 触发条件 | 版本位 |
|---|---|
| 安全漏洞修复 | PATCH |
| 线上崩溃修复 | PATCH |
| 一组功能完成 | MINOR |
| 破坏性重构完成 | MAJOR |
| 协议 adapter 从 beta 转 stable | MINOR |
| 用户明确要求紧急修复 | PATCH |

### 3.3 发布周期建议

| 版本位 | 周期 | 说明 |
|---|---|---|
| PATCH | 按需 | 有安全或崩溃就发，不设固定周期 |
| MINOR | 约 4~8 周一次 | 攒一批功能一起发 |
| MAJOR | 按承诺 | 1.0 之前不轻易发；1.0 之后必须提前一个 MINOR 预告 |

### 3.4 不发版的情况

以下改动必须攒着，等下一个自然版本一起发：

- 文档更新
- 注释修改
- 内部重构（对外无行为变化）
- CI / 构建脚本调整
- 单个小 bug，但有更重要的版本在路上
- 仅开发依赖变更
- 代码格式化

禁止为上述改动单独发版。

---

## 第四章 预发布版本

### 4.1 预发布阶段

预发布必须按以下顺序推进，不得跳级：

```text
alpha → beta → rc → 正式版
```

| 阶段 | 含义 | 允许的操作 |
|---|---|---|
| alpha | 内部测试 | 功能可增减，API 可变 |
| beta | 公开测试 | 功能冻结，只修 bug |
| rc | 候选发布 | 只修阻断性 bug |
| 正式版 | 对外承诺 | 不再改动 |

### 4.2 预发布版本的版本号

```text
0.5.0-alpha.1
0.5.0-alpha.2
0.5.0-beta.1
0.5.0-beta.2
0.5.0-rc.1
0.5.0
```

规则：

- 同一阶段的序号必须连续
- 进入 beta 后不得再增删功能
- 进入 rc 后不得再改行为
- rc 到正式版之间不得再插新版本

### 4.3 预发布与产物的关系

预发布可以只针对单个产物，但版本号仍统一。

```text
0.5.0-beta.1
├── onebot:    stable（继承上一稳定版）
└── official:  beta（本次预发布对象）
```

禁止为单个产物单独发明版本号。

---

## 第五章 产物成熟度表达

### 5.1 成熟度不进版本号

产物成熟度（stable / beta / experimental）必须用独立字段表达，不得写进版本号。

禁止：

```text
❌ 0.5.0-official-beta
❌ 0.5.0-beta-official
```

必须：

```text
✅ PyPI 版本号：0.5.0
✅ Docker tag：0.5.0-official
✅ 成熟度写在 CHANGELOG 和 README 的产物表里
```

### 5.2 成熟度定义

| 成熟度 | 含义 | 承诺 |
|---|---|---|
| stable | 生产可用 | 遵循 SemVer，破坏性变更走 MAJOR |
| beta | 公开测试 | 可能有破坏性变更，但会提前公告 |
| experimental | 实验性 | 随时可能变更或移除，不建议生产使用 |

### 5.3 成熟度转换规则

- experimental → beta：至少连续 2 个 MINOR 无破坏性变更
- beta → stable：至少连续 3 个月无破坏性变更，且有测试覆盖
- 任何阶段回退必须在大版本中公告

---

## 第六章 0.x 与 1.0 的边界

### 6.1 0.x 阶段的特殊性

0.x 阶段按 SemVer 规则，任何版本都可能有破坏性变更。

必须在 README 明确写出：

```text
0.x：API 和配置可能破坏性变更，升级前必看 CHANGELOG
1.0：插件 SDK 冻结，配置格式稳定，破坏性变更只在大版本
```

### 6.2 1.0 的发布条件

发布 1.0 必须同时满足：

- 插件 API 锁 1，dict 签名已移除
- 配置 schema 稳定，`secret_key` 等关键字段已强制
- onebot adapter 稳定运行 ≥ 3 个月
- official adapter 至少为 beta
- Web 面板安全整改完成（bcrypt / CSRF / shell=False）
- CI 全套通过（ruff / lint-imports / pytest / node test）
- 文档站上线

未满足上述条件，禁止发布 1.0。

### 6.3 1.0 之后的承诺

1.0 发布后：

- 破坏性变更必须走 MAJOR
- MAJOR 发布前必须至少有一个 MINOR 作为过渡期
- 过渡期内必须提供兼容层和 deprecation 警告
- 兼容层保留至少一个 MINOR 周期

---

## 第七章 CHANGELOG 规范

### 7.1 章节结构

CHANGELOG 必须按以下固定顺序组织：

```markdown
## vX.Y.Z

### Core（三产物共享）
- ...

### OneBot（普通版）
- ...

### QQ Official（官方版）
- ...

### All（合并版特有）
- ...

### 升级说明
- ...

### 破坏性变更
- ...
```

### 7.2 章节标注规则

- Core 章节：影响所有产物的变更
- 产物章节：只影响该产物的变更
- 若某产物本版本无变更，写「无变更」，不省略章节
- 破坏性变更必须在章节标题前加 `[BREAKING]`

```markdown
### [BREAKING] Core
- 移除 dict 插件签名
```

### 7.3 升级说明必须包含

每次发版，升级说明章节必须写清：

- 是否需要改配置
- 是否需要改插件代码
- 是否需要重新生成密钥或迁移数据
- 回滚方式

没有升级说明的版本，禁止发版。

---

## 第八章 命名对照表

### 8.1 各层命名规则

| 层 | 规则 | 示例 |
|---|---|---|
| PyPI 包名 | 固定 `nestbot` | `pip install nestbot[onebot]==0.4.0` |
| extras 名 | 连字符，不用下划线 | `onebot` / `qq-official` / `all` |
| 版本号 | SemVer，不带产物名 | `0.4.0` |
| 预发布后缀 | 标准后缀 | `-beta.1` / `-rc.1` / `.dev3` |
| Docker 精确 tag | `<version>-<product>` | `0.4.0-onebot` |
| Docker 浮动 tag | `<product>` | `onebot` / `official` / `latest` |
| Docker 预发布 tag | `<version>-<product>-<stage>` | `0.5.0-official-beta` |
| Release wheel | `nestbot-<version>-py3-none-any.whl` | `nestbot-0.4.0-py3-none-any.whl` |
| Release sdist | `nestbot-<version>.tar.gz` | `nestbot-0.4.0.tar.gz` |
| Release 配置包 | `nestbot-<product>-<version>.zip` | `nestbot-onebot-0.4.0.zip` |
| 安装脚本 | 单一 `install.sh`，参数选版本 | `bash install.sh onebot` |

### 8.2 Docker tag 矩阵

| tag | 指向 | 可变性 |
|---|---|---|
| `X.Y.Z-onebot` | 精确版本普通版 | 不可变 |
| `X.Y.Z-official` | 精确版本官方版 | 不可变 |
| `X.Y.Z` | 精确版本合并版 | 不可变 |
| `onebot` | 最新稳定普通版 | 可变 |
| `official` | 最新稳定官方版 | 可变 |
| `latest` | 最新稳定合并版 | 可变 |
| `X.Y.Z-official-beta` | 官方版预发布 | 不可变 |
| `dev` | 最新开发构建 | 可变 |

规则：

- 精确版本 tag 一经发布，永不覆盖
- 浮动 tag 可随新版本移动
- 预发布 tag 不占用精确版本 tag

---

## 第九章 操作流程

### 9.1 日常开发

```text
1. 开发者在分支提交代码
2. CI 自动产出 X.Y.Z.devN
3. PR 合入 main
4. 不 bump 版本号
```

### 9.2 准备发版

```text
1. 确认本次版本位（PATCH / MINOR / MAJOR）
2. 按第二章边界裁决规则判定
3. 更新 CHANGELOG
4. 若为破坏性变更，确认兼容层和 deprecation 已就位
5. 提交版本 bump commit
6. 打 tag：vX.Y.Z
7. 推送 tag，触发 Release workflow
```

### 9.3 Release workflow 必须做的事

```text
1. 构建 wheel 和 sdist
2. 构建三个 Docker 镜像
3. 推精确版本 tag 和浮动 tag
4. 生成 SHA256SUMS
5. 生成三个配置 zip
6. 生成 install.sh
7. 发布 Release 页
8. 发布 PyPI
9. 更新文档站版本
```

### 9.4 回滚流程

```text
1. 恢复 data/ 备份
2. pip install nestbot==<上一版本>
3. 重新运行 install.sh
4. 在 CHANGELOG 记录回滚原因
```

回滚不删除已发布的版本号和 Docker tag，只标记为 yanked。

---

## 第十章 反模式清单

以下行为禁止：

| 反模式 | 禁止原因 |
|---|---|
| 每 commit 递增版本号 | 版本号失去承诺意义 |
| 版本号带产物名 | 破坏三产物统一版本 |
| 三个独立 PyPI 包 | 依赖版本同步变成噩梦 |
| 为单个产物单独发明版本号 | 破坏统一序列 |
| 不发 CHANGELOG 直接发版 | 用户无法判断影响 |
| 升级说明缺失 | 用户升级即赌博 |
| 精确版本 Docker tag 被覆盖 | 破坏不可变性 |
| 预发布阶段跳级 | 未经验证的代码直接进正式版 |
| 0.x 阶段不敢破坏 | 0.x 就是用来破坏的 |
| 未达条件强行发 1.0 | 1.0 承诺无法兑现 |
| 为文档改动单独发版 | 浪费版本号 |
| 成熟度写进版本号 | 混淆版本语义 |

---

## 第十一章 验收清单

每次发版前必须逐项确认：

**版本号**
- [ ] 版本位判定符合第二章边界裁决规则
- [ ] 版本号中不含产物名
- [ ] 预发布使用标准后缀
- [ ] 三产物共用同一版本号

**CHANGELOG**
- [ ] 按第七章固定章节结构组织
- [ ] 破坏性变更有 `[BREAKING]` 标注
- [ ] 升级说明包含配置、插件、密钥、回滚四项
- [ ] 无变更的产物章节写明「无变更」

**产物**
- [ ] wheel 和 sdist 已构建
- [ ] 三个 Docker 镜像已构建
- [ ] 精确版本 tag 不可变
- [ ] 浮动 tag 指向最新稳定版
- [ ] SHA256SUMS 覆盖全部产物
- [ ] 三个配置 zip 的版本号一致

**成熟度**
- [ ] 各产物成熟度已更新
- [ ] 成熟度转换符合第五章规则
- [ ] 成熟度写入 README 产物表

**1.0 特殊检查**（仅 1.0 发布时）
- [ ] 第 6.2 节全部条件满足
- [ ] 兼容层已移除
- [ ] dict 签名已移除
- [ ] 文档站已上线

---

## 第十二章 修订

本守则的修订必须：

- 通过 PR 提交
- 在 CHANGELOG 的 Core 章节记录
- 修订本身不改变已有版本的语义
- 修订后新版本必须遵循新守则

本守则自 v0.4.0 起生效。

---

## 附：一句话总纲

版本号是对外承诺，不是构建流水号。

- 每位数字有严格定义，边界裁决往高位判。
- 日常改动走 dev，正式版本号只在有对外意义且攒够一批时占用。
- 三产物共用版本号，成熟度用独立字段表达。
- 0.x 大胆破坏，1.0 之后严格守约。
- CHANGELOG 没有升级说明，版本不许发。

---

# 附录（2026-12-04 核对，非守则条款，落地前必读）

## 附 A. 与当前仓库的对照

| 守则要求 | 仓库现状（2026-12-04） | 状态 |
|---|---|---|
| PyPI 包 `nestbot` + extras `onebot` / `qq-official` / `all` | 无 `pyproject.toml` / `setup.py`，未打包 | ❌ 未落地 |
| 版本号按 `0.4.0` 起 | `README.md` 与 `脚本/install.sh` 均为 **1.1.0** | ⚠️ 冲突（见附 D） |
| 三产物自建 Docker 镜像 | 只依赖 NapCat 官方镜像，无自建镜像 | ❌ 未落地 |
| Release workflow（wheel/sdist/3 镜像/checksums/3 配置 zip） | 本副本无 `.github/`；发布靠手工脚本 | ❌ 未落地 |
| 公开发版 CHANGELOG（§7 结构） | 无公开 CHANGELOG | ❌ 未落地 |
| `install.sh <product>` 参数化 | 现行 `install.sh` 是菜单式，无 product 参数 | ❌ 未落地 |
| `test_no_secrets` / CI 全套（§6.2） | 仅有 `tests/`（unittest），无 lint/CI | ⚠️ 部分 |

## 附 B. 落地前置件（按依赖顺序）

1. `pyproject.toml`：包名 `nestbot`、extras 三个、**单一版本源**（`nestbot/__init__.py::__version__` 或 `dynamic = ["version"]`）。
2. 公开发版 `CHANGELOG.md`：按 §7 结构；与记忆时间线分离（见附 C）。
3. `.github/workflows/release.yml`：按 §9.3 九步。
4. `install.sh --product onebot|official|all`（保留现有菜单作为无参入口）。
5. 三个 Dockerfile 或一个多阶段 Dockerfile + build-arg `PRODUCT`。
6. `nestbot --version` 与 `python -c "import nestbot;print(nestbot.__version__)"` 同源。
7. 版本判断脚本（CI 里校验 tag 与包版本一致、产物名与 §8.1 一致）。

## 附 C. 命名冲突：`CHANGELOG` 有两个语义

- 守则 §7：`CHANGELOG.md` = **每个 release 一节**（Core / OneBot / QQ Official / All / 升级说明 / 破坏性变更）。
- 记忆体系：`private/docs/CHANGELOG.md` = **项目全部改动的按日时间线**（2026-09-23 → 12-03，111 条）。

两者同名不同义。建议：
- 公开发版说明占 `CHANGELOG.md`（§7 结构，随 tag 发布）；
- 记忆时间线改名为 `private/docs/HISTORY.md`，并同步 `CLAUDE.md` 导航。

否则下一个人一定会把"发布说明"写进时间线，或把"逐日流水"贴进 Release。

## 附 D. 版本基线冲突（需拍板）

- 守则：`nestbot==0.4.0` 起，0.x 阶段允许破坏性变更。
- 仓库：README / `install.sh` / Release 页均为 **1.1.0**。

两者不可能同时成立。三种解释，需选一个：

| 选项 | 含义 | 代价 |
|---|---|---|
| A | 守则面向规划中的 `nestbot` PyPI 包（新线从 0.4.0 起），现有 1.1.0 脚本部署线继续独立 | 需要两套版本号并存，必须写清"哪条线对外" |
| B | 现有仓库重编号到 0.4.x | 改 README / install.sh / Release 页 / 历史 tag，且 1.1.0 用户升级语义要重新解释 |
| C | 守则的 0.4.0 是笔误，从 1.1.x 起适用 | 第六章整体失效（已在 1.0 之后，0.x 条款不适用） |

**在拍板前，本守则只作为目标态参考，不作为当前发版依据**；现行发版仍按 `private/docs/OPS.md` 的部署流程走。
