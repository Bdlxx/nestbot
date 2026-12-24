"""插件详情页（plugin_info）测试 + 配置页 Tab 静态断言。"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)


class PluginInfoPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ui_pages
        cls.ui = ui_pages

    def test_plugin_info_registered_and_renders(self):
        self.assertIn("plugin_info", self.ui.PAGES)
        info = {"key": "demo", "name_cn": "演示插件", "name_en": "demo",
                "description": "一句描述", "desc": "一句描述", "version": "1.2.3",
                "author": "tester", "config_file": "demo_config.json",
                "doc": "这是说明文档\n第二行", "field_count": 2,
                "groups": [{"name": "组一", "count": 1, "labels": ["A项"]},
                           {"name": "组二", "count": 1, "labels": ["B项"]}]}
        r = self.ui.render_page("plugin_info", {"plugin_info": info})
        h = r["html"]
        for k in ("演示插件", "demo", "1.2.3", "tester", "这是说明文档", "组一", "组二", "去配置", "返回插件配置"):
            self.assertIn(k, h)
        self.assertEqual("插件详情", r["crumb"])

    def test_plugin_info_without_key(self):
        h = self.ui.render_page("plugin_info", {"plugin_info": None})["html"]
        self.assertIn("没有指定插件", h)

    def test_config_page_has_detail_button_and_tabs(self):
        with open(os.path.join(ROOT, "web", "panel_pages.py"), encoding="utf-8") as f:
            self.assertIn("data-cfg-detail", f.read())
        with open(os.path.join(ROOT, "web", "panel", "cfg_form.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("data-cf-tab", js)
        self.assertIn('data-goto=""', js)          # 「全部」Tab


class PluginInfoDataTest(unittest.TestCase):
    def test_reads_metadata_docstring_and_schema_groups(self):
        import web.api as api
        with tempfile.TemporaryDirectory(prefix="pinfo-") as td:
            src = os.path.join(td, "demoplug.py")
            with open(src, "w", encoding="utf-8") as f:
                f.write('"""演示说明文档。\n\n第二段。"""\n'
                        '__plugin_name_cn__ = "演示"\n'
                        '__plugin_version__ = "1.2.3"\n'
                        '__plugin_author__ = "tester"\n'
                        '__config_schema__ = {\n'
                        '  "a": {"type": "text", "label": "A项", "group": "组一"},\n'
                        '  "b": {"type": "bool", "label": "B项", "group": "组二"},\n'
                        '}\n')
            info = api._plugin_info_data(td, "demo", {"name_en": "demoplug", "name_cn": "演示"})
        self.assertEqual("1.2.3", info["version"])
        self.assertEqual("tester", info["author"])
        self.assertIn("演示说明文档", info["doc"])
        self.assertEqual(2, info["field_count"])
        self.assertEqual({"组一", "组二"}, {g["name"] for g in info["groups"]})
        # 只读解析，不执行插件代码（没有 __plugin_* 副作用）


    def test_prefers_readme_file_and_renders_markdown(self):
        import web.api as api
        with tempfile.TemporaryDirectory(prefix="pinfo-rd-") as td:
            with open(os.path.join(td, "demoplug.py"), "w", encoding="utf-8") as f:
                f.write('"""fallback docstring"""\n')
            os.makedirs(os.path.join(td, "docs", "plugins"))
            with open(os.path.join(td, "docs", "plugins", "demoplug.md"), "w", encoding="utf-8") as f:
                f.write("# 演示 README\n\n- 第一条\n- 第二条\n")
            info = api._plugin_info_data(td, "demo", {"name_en": "demoplug"})
        self.assertIn("演示 README", info["readme"])
        self.assertIn("第一条", info["readme"])
        import ui_pages
        h = ui_pages.render_page("plugin_info", {"plugin_info": info})["html"]
        self.assertIn("演示 README", h)
        self.assertIn("<li>第一条</li>", h)
        self.assertIn("<h2", h)          # markdown 渲染成标题


if __name__ == "__main__":
    unittest.main()

