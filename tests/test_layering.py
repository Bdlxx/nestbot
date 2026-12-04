"""分层边界测试（棘轮式）：只允许"已登记"的反向 import，新增即失败。
为什么不用 import-linter：
    本仓库没有 pyproject / CI / 额外依赖，测试入口是 `python -m unittest`；
    用 AST 扫一遍 import 图，零依赖、零配置，跟现有测试一起跑。

规则（"向下依赖"）：
    web → 装配层(main.py) → transports / platforms / delivery / core / plugins → utils
    - core / utils / plugins 必须干净：只依赖自己和 stdlib；plugins 额外允许 requests。
    - 任何包都不许 import web（面板永远是最外层）。
    - transports 不许 import delivery / plugins（通道层不该知道投递器和业务）。
    - delivery 不许 import transports（投递器只认 core 的 Capabilities 契约）。
    - platforms（协议层）不许 import plugins / transports（协议不该知道业务和通道）。
    - nestbot（内嵌 NoneBot 的适配层）不许 import core 及线上四层。

扫描范围：
    只扫主仓的框架包（core / utils / plugins / transports / platforms / delivery / nestbot / web）。
    `template_instance/plugins/` 与 `.plugin-src/` 是部署副本/插件仓 checkout，不属于主仓框架源码，
    故意不扫；它们与主仓 `plugins/` 的一致性由 `docs/框架分层评审.md` §5.6 的同步要求保证。
    将来新增 `app/`（组装层）时，记得把它加进 SCAN 并补上它的 FORBIDDEN 规则。

棘轮机制：
    KNOWN_BACK_EDGES 是**当前已存在、已登记**的反向边（带原因）。测试只禁止
    "新增"反向边；清理掉一条就来这里删一条，债务只减不增。
    新增反向边时如果确实必要，必须同时改这里并写清原因——这就是"用工具强制边界"。

改这个文件前先读 `docs/框架分层评审.md` 第 4 节（现状 import 图）。
"""

import ast
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 顶层包 → 禁止 import 的顶层包（严格规则，不允许例外）
FORBIDDEN = {
    "core": {"utils", "plugins", "platforms", "transports", "delivery", "web", "nestbot"},
    "utils": {"core", "plugins", "platforms", "transports", "delivery", "web", "nestbot"},
    "plugins": {"core", "platforms", "transports", "delivery", "web", "nestbot"},
    "transports": {"delivery", "plugins", "web"},
    "platforms": {"plugins", "transports", "delivery", "web"},
    "delivery": {"plugins", "transports", "web"},
    "nestbot": {"core", "plugins", "platforms", "transports", "delivery", "web"},
    "web": set(),  # 最外层，可以 import 任何东西
}

# 已登记的反向边：{(importer_pkg, imported_pkg): {"files": {...}, "why": "..."}}
# 登记到**文件**一级，而不是包一级：否则 `delivery → transports` 整包放行，
# 新文件再 import transports 也不会红（这正是第一版评审漏掉的口子）。
# 清理一条就从字典里删一条；债务只减不增。
KNOWN_BACK_EDGES = {
    ("delivery", "transports"): {
        "files": {"delivery/planner.py", "delivery/router.py"},
        "why": (
            "planner/router 用 transports.base.Capabilities 做能力矩阵；"
            "正解是把 Capabilities 挪到 core/contracts.py（P6-2）"
        ),
    },
    ("transports", "delivery"): {
        "files": {"transports/dual.py"},
        "why": "DualHost 组装器临时放在通道层；正解是挪到 app/dual_host.py（P6-2）",
    },
    ("platforms", "plugins"): {
        "files": {"platforms/qq_official.py"},
        "why": "qq_official.py:1594 自己 import plugins 并加载插件链；正解是把插件链抽成 app/（P6-2）",
    },
}

# 扫哪些目录（主仓框架源码；部署副本 template_instance / .plugin-src 不扫，见文件头）
SCAN = ("core", "utils", "plugins", "transports", "platforms", "delivery", "nestbot", "web")


def _top(name: str) -> str:
    return (name or "").split(".", 1)[0]


def _iter_py(pkg: str):
    base = os.path.join(ROOT, pkg)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def _relative_target(path: str, node: ast.ImportFrom) -> str:
    """把相对 import 解析成它真正指向的顶层包。

    例：delivery/router.py 里 `from .planner import x` → "delivery"；
        `from ..utils import y`（level=2）→ "utils"。
    之前把 level>0 一律记成"当前文件所在包"，跨包相对 import 会漏检。
    """
    pkg_parts = os.path.relpath(os.path.dirname(path), ROOT).split(os.sep)
    up = max(node.level - 1, 0)  # level=1 → 当前包；level=2 → 父包
    base = pkg_parts[: len(pkg_parts) - up] if up else pkg_parts
    if base:
        return _top(base[0])
    return _top(node.module or "")


# 字符串形式的动态 import：importlib.import_module("plugins.x") / __import__("transports")
# 变量形式的（import_module(mod)）静态无法判定，属已知盲区：全仓只有插件热重载那两处，
# 其模块名来自已加载插件，且平台→插件的静态边已经登记。
_DYN_IMPORT = re.compile(
    r"""(?:import_module|__import__)\(\s*[fr]?["']([A-Za-z_][\w.]*)"""
)


def _imports(path: str) -> set[str]:
    """收集一个文件里的全部 import 顶层包名（含函数内延迟、相对、字符串动态 import）。"""
    with open(path, encoding="utf-8", errors="replace") as f:
        src = f.read()
    tree = ast.parse(src, filename=path)
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add(_top(a.name))
        elif isinstance(node, ast.ImportFrom):
            out.add(_relative_target(path, node) if node.level else _top(node.module or ""))
    for m in _DYN_IMPORT.finditer(src):
        out.add(_top(m.group(1)))
    return out - {""}


class LayeringTest(unittest.TestCase):
    def test_no_new_back_edges(self):
        """任何"层 → 上层"的新 import 都失败；已登记债务按**文件**放行，不按包放行。"""
        violations = []
        for pkg in SCAN:
            for path in _iter_py(pkg):
                rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
                for dep in sorted(_imports(path)):
                    if dep not in FORBIDDEN[pkg]:
                        continue
                    known = KNOWN_BACK_EDGES.get((pkg, dep))
                    if known and rel in known["files"]:
                        continue
                    violations.append(f"{rel}: {pkg} → {dep}")
        self.assertEqual(
            [], violations,
            "出现新的反向依赖（要么拆掉，要么在 KNOWN_BACK_EDGES 里按文件登记原因）：\n  "
            + "\n  ".join(violations),
        )

    def test_known_edges_are_still_real(self):
        """登记过的反向边：文件仍存在、且仍真的 import 了它；否则必须删登记（防僵尸）。"""
        stale = []
        for (pkg, dep), info in KNOWN_BACK_EDGES.items():
            present = {
                os.path.relpath(p, ROOT).replace(os.sep, "/")
                for p in _iter_py(pkg) if dep in _imports(p)
            }
            gone = sorted(info["files"] - present)
            if gone:
                stale.append(f"({pkg!r}, {dep!r}) 登记文件已不再 import：{gone}")
        self.assertEqual(
            [], stale,
            "这些反向依赖已经不存在了，请从 KNOWN_BACK_EDGES 删除：\n  " + "\n  ".join(stale),
        )

    def test_plugins_only_touch_utils(self):
        """插件唯一依赖面是 utils（+ stdlib / requests）：这是插件生态的稳定契约。"""
        bad = []
        for path in _iter_py("plugins"):
            rel = os.path.relpath(path, ROOT)
            for dep in sorted(_imports(path)):
                if dep in FORBIDDEN["plugins"]:
                    bad.append(f"{rel}: {dep}")
        self.assertEqual([], bad, "插件 import 了框架内部模块：\n  " + "\n  ".join(bad))


if __name__ == "__main__":
    unittest.main()
