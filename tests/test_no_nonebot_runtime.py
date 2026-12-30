"""源码棘轮：内置 NoneBot 运行时已彻底移除，防止重新引入。

覆盖范围：
- 目录：仓库根与 tests/fixtures 下不得出现运行时包/插件目录；
- Python import：不得 import nonebot / nestbot（含延迟 import 与字符串动态 import）；
- 文本字面量：不得出现运行时开关、注入调用与依赖声明。

白名单（与运行时无关，必须保留，不得误报）：
- 面板环境变量 NESTBOT_PANEL_CONFIG / NESTBOT_INSTANCES_ROOT；
- 说明性文字「不引 nonebot」「不依赖 nonebot」「独立于 nestbot」等；
- 本测试文件自身（为断言上述字面量必然包含它们，扫描时跳过自身）。

跑法：python -m unittest tests.test_no_nonebot_runtime -v
"""

import ast
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SELF = os.path.abspath(__file__)

# 虚拟环境 / 依赖 / 私有资料 / 本地临时脚本 / 编译产物不参与扫描
SKIP_DIRS = {
    ".git", ".venv", "venv", ".deps", ".plugin-src", "private", ".tools",
    "__pycache__", "node_modules", "build", "dist", ".pytest_cache",
}
SCAN_EXTS = {
    ".py", ".sh", ".bash", ".bat", ".md", ".txt", ".json",
    ".yml", ".yaml", ".service", ".html", ".js", ".css",
}

REMOVED_DIRS = (
    "nestbot",
    "nonebot_plugins",
    os.path.join("tests", "fixtures", "nonebot_plugins"),
)

FORBIDDEN_MODULES = frozenset({"nonebot", "nestbot"})
FORBIDDEN_LITERALS = (
    "NESTBOT_ENABLED",
    "_nestbot.submit",
    "import nonebot",
    "from nonebot",
    "nonebot2==",
    "nonebot-adapter-onebot==",
)

# 白名单：先从文本行中剔除这些token，再检查禁用字面量，避免误伤面板环境变量与说明文字。
WHITELIST_TOKENS = (
    "NESTBOT_PANEL_CONFIG",
    "NESTBOT_INSTANCES_ROOT",
    "不引 nonebot",
    "不依赖 nonebot",
    "独立于 nestbot",
    "不依赖 nestbot",
)

_DYN_IMPORT = re.compile(
    r"""(?:import_module|__import__)\(\s*[fr]?["']([A-Za-z_][\w.]*)"""
)


def _top(name: str) -> str:
    return (name or "").split(".", 1)[0]


def _iter_source_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fn in sorted(filenames):
            if os.path.splitext(fn)[1].lower() not in SCAN_EXTS:
                continue
            p = os.path.abspath(os.path.join(dirpath, fn))
            if p == SELF:
                continue
            yield p


def _rel(path: str) -> str:
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def _python_imports(path: str) -> set[str]:
    """收集一个 .py 文件里的全部 import 顶层包名（含函数内延迟 import）及字符串动态 import。"""
    with open(path, encoding="utf-8", errors="replace") as f:
        src = f.read()
    tree = ast.parse(src, filename=path)
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add(_top(a.name))
        elif isinstance(node, ast.ImportFrom):
            if not node.level:
                out.add(_top(node.module or ""))
    for m in _DYN_IMPORT.finditer(src):
        out.add(_top(m.group(1)))
    return out - {""}


def _strip_whitelist(line: str) -> str:
    clean = line
    for tok in WHITELIST_TOKENS:
        clean = clean.replace(tok, "")
    return clean


class NoNoneBotRuntimeTest(unittest.TestCase):
    def test_removed_directories_absent(self):
        present = [d for d in REMOVED_DIRS if os.path.isdir(os.path.join(ROOT, d))]
        self.assertEqual([], present, "以下已移除的运行时目录又出现了：%s" % present)

    def test_no_nonebot_python_imports(self):
        bad = []
        for path in _iter_source_files():
            if not path.endswith(".py"):
                continue
            try:
                imports = _python_imports(path)
            except SyntaxError as e:
                self.fail("%s 语法错误：%s" % (_rel(path), e))
            for mod in sorted(imports & FORBIDDEN_MODULES):
                bad.append("%s: import %s" % (_rel(path), mod))
        self.assertEqual([], bad, "源码重新引入了已移除的运行时模块：\n  " + "\n  ".join(bad))

    def test_no_runtime_tokens_in_sources(self):
        bad = []
        for path in _iter_source_files():
            with open(path, encoding="utf-8", errors="replace") as f:
                for lineno, line in enumerate(f, 1):
                    clean = _strip_whitelist(line)
                    for lit in FORBIDDEN_LITERALS:
                        if lit in clean:
                            bad.append("%s:%d: %s" % (_rel(path), lineno, lit))
        self.assertEqual([], bad, "源码出现已移除运行时的残留：\n  " + "\n  ".join(bad))

    def test_whitelist_does_not_mask_forbidden_tokens(self):
        """白名单只豁免面板环境变量与说明文字，不豁免同一行上的真正残留。"""
        self.assertEqual(" = ", _strip_whitelist("NESTBOT_PANEL_CONFIG = "))
        self.assertIn("_nestbot.submit", _strip_whitelist(
            "NESTBOT_INSTANCES_ROOT; _nestbot.submit(event)"))
        self.assertNotIn("import nonebot", _strip_whitelist("# 不引 nonebot / tortoise"))


if __name__ == "__main__":
    unittest.main()
