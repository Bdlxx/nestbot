#!/usr/bin/env python3
"""静态资源版本号必须等于文件内容 md5 前 8 位。

`web/panel/index.html` 用 `?v=` 做缓存失效；以前是手改，改完样式忘记提升版本，
用户就一直在拿旧 CSS（历史上踩过多次）。现在由 `脚本/bump_assets.py` 生成，
本测试负责拦住"改了文件忘了跑脚本"的情况。

跑法：cd /root/botnest && python3 -m unittest tests.test_asset_versions -v
"""
import hashlib
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, 'web', 'panel')
INDEX = os.path.join(PANEL, 'index.html')
RE = re.compile(r'\b(?:href|src)="([A-Za-z0-9_./-]+\.(?:css|js))\?v=([A-Za-z0-9_.-]*)"')


def md5_8(path):
    with open(path, 'rb') as f:
        return hashlib.md5(f.read()).hexdigest()[:8]


class AssetVersionTest(unittest.TestCase):
    def test_versions_match_file_hash(self):
        with open(INDEX, encoding='utf-8') as f:
            text = f.read()
        bad = []
        for rel, ver in RE.findall(text):
            path = os.path.join(PANEL, rel)
            if not os.path.isfile(path):
                continue
            want = md5_8(path)
            if ver != want:
                bad.append(f'{rel}: 页面写 {ver or "(空)"}，实际 {want}')
        self.assertEqual(bad, [], '静态资源版本号过期，请运行 python3 脚本/bump_assets.py：\n'
                                  + '\n'.join(bad))

    def test_every_loaded_asset_is_hashed(self):
        """页面加载的本地 css/js 必须带 ?v=（否则浏览器会长期用缓存）"""
        with open(INDEX, encoding='utf-8') as f:
            text = f.read()
        missing = [m for m in re.findall(r'\b(?:href|src)="([A-Za-z0-9_./-]+\.(?:css|js))(?!\?v=)"', text)
                   if os.path.isfile(os.path.join(PANEL, m))]
        self.assertEqual(missing, [], f'这些资源没带 ?v=：{missing}')


if __name__ == '__main__':
    unittest.main()
