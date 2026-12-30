"""N-4 回归：SearXNG 配置不落明文密钥、不指向作者域名，保留必要搜索项。"""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = os.path.join(ROOT, "searxng", "config", "settings.yml")


class SearXngSettingsTest(unittest.TestCase):
    def setUp(self):
        with open(SETTINGS, encoding="utf-8") as f:
            self.text = f.read()
        self.active = [ln.strip() for ln in self.text.splitlines()
                       if ln.strip() and not ln.strip().startswith('#')]

    def test_no_hardcoded_secret_key(self):
        self.assertNotIn("BhqpmMQHxzsDgBAnPV9kKf54YeRB4AcX", self.text)
        self.assertFalse([ln for ln in self.active if re.match(r"^secret_key\s*:", ln)],
                         "密钥必须由启动环境变量注入，不能写入 settings.yml")
        self.assertIn("SEARXNG_SECRET", self.text)
        self.assertIn("SEARXNG_SECRET_KEY", self.text)

    def test_no_author_contact_url(self):
        self.assertNotIn("bot.bdlxx.com", self.text)
        self.assertFalse([ln for ln in self.active if re.match(r"^contact_url\s*:", ln)
                          and "bdlxx.com" in ln])

    def test_required_search_settings_kept(self):
        self.assertIn("use_default_settings: true", self.active)
        self.assertIn("image_proxy: true", self.active)
        self.assertIn('default_lang: "zh-CN"', self.active)
        self.assertIn("- html", self.active)
        self.assertIn("- json", self.active)


if __name__ == "__main__":
    unittest.main()
