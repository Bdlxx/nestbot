"""结构性回归守卫（AST 静态断言，跟 test_layering.py 同一套思路）。

守两条"改起来只差一个缩进、但后果很大"的约定：

1. `main.py` 的插件加载循环必须用 try 包住 `import_module` ——
   否则任一插件导入期副作用失败，整个 bot 起不来（官方侧一直是 try/continue）。
2. `platforms/qq_official.py` 的 `set_http_backend` 必须写在 `install_global` 的
   if 分支**里面** —— 漏在外面会让 dual 实例的 http_get 被官方后端全接管，
   NapCat 侧点赞/成员列表/群名查询全部静默失效。

跑法：python -m unittest tests.test_structural_guards -v
"""

import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _parse(rel):
    path = os.path.join(ROOT, rel)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return text, ast.parse(text, filename=path)


class PluginLoadGuardTest(unittest.TestCase):
    def test_main_wraps_plugin_import_in_try(self):
        text, tree = _parse("main.py")
        loops = [n for n in ast.walk(tree) if isinstance(n, ast.For)
                 and "iter_modules" in (ast.get_source_segment(text, n.iter) or "")]
        self.assertTrue(loops, "没找到插件加载循环（main.py 结构变了？）")
        for loop in loops:
            first = loop.body[0]
            self.assertIsInstance(
                first, ast.Try,
                "main.py 插件加载循环的第一句不是 try：插件导入失败会拖垮整个 bot")
            calls = [n for n in ast.walk(first)
                     if isinstance(n, ast.Call)
                     and (getattr(n.func, "id", "") == "import_module"
                          or getattr(n.func, "attr", "") == "import_module")]
            self.assertTrue(calls, "try 里没有 import_module（守卫失效）")


    def test_main_uses_isolated_runner(self):
        """插件调用必须经 run_plugin（异常/慢调用隔离），不许再裸调 handler(event)。"""
        _text, tree = _parse("main.py")
        calls = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "run_plugin"]
        self.assertTrue(calls, "main.py 没走 utils.plugin_runner.run_plugin")


class OfficialGlobalGuardTest(unittest.TestCase):
    def test_set_http_backend_is_inside_install_global(self):
        text, tree = _parse("platforms/qq_official.py")
        guards = [n for n in ast.walk(tree) if isinstance(n, ast.If)
                  and "install_global" in (ast.get_source_segment(text, n.test) or "")]
        self.assertTrue(guards, "没找到 install_global 分支")

        calls = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "set_http_backend":
                calls.append(n)
        self.assertTrue(calls, "没找到 set_http_backend 调用（被删了？）")
        for call in calls:
            inside = any(g.lineno <= call.lineno <= (g.end_lineno or g.lineno)
                         for g in guards)
            self.assertTrue(
                inside,
                f"qq_official.py:{call.lineno} 的 set_http_backend 不在 install_global "
                f"分支里 —— dual 会抢走全局 http 后端（点赞/成员列表/群名会失效）")

    def test_dual_installs_and_resets_http_router(self):
        text, _tree = _parse("transports/dual.py")
        self.assertIn("set_http_backend(self._http_route)", text,
                      "DualHost 没装分流后端")
        self.assertIn("set_http_backend(None)", text,
                      "DualHost.stop 没卸载后端，NapCat-only 回落路径会脏")


if __name__ == "__main__":
    unittest.main()
