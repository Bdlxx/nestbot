#!/usr/bin/env python3
"""把 `web/panel/index.html` 里的静态资源版本号刷成文件内容的 md5 前 8 位。

为什么要有这个脚本：`?v=` 原来是手改的，改完样式忘了提升就等于没发布（用户拿旧缓存，
历史上踩过多次）。现在改成从内容算，跑一次就对；`tests/test_asset_versions.py` 会检查
"页面里的版本号 == 文件 md5 前 8 位"，忘了跑测试就会红。

用法：
    python3 脚本/bump_assets.py            # 改写 index.html
    python3 脚本/bump_assets.py --check    # 只检查（不一致退出码 1）
"""
import hashlib
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, 'web', 'panel', 'index.html')
PANEL_DIR = os.path.join(ROOT, 'web', 'panel')

# href="panel.css?v=xxxx" / src="cfg_form.js?v=xxxx" / href="lx.css?v=1"
RE = re.compile(r'(?P<attr>\b(?:href|src)=")(?P<file>[A-Za-z0-9_./-]+\.(?:css|js))(\?v=)(?P<ver>[A-Za-z0-9_.-]*)(?P<q>")')


def md5_8(path):
    with open(path, 'rb') as f:
        return hashlib.md5(f.read()).hexdigest()[:8]


def scan(text):
    """→ [(整段匹配, 文件相对路径, 当前版本, 期望版本)]"""
    out = []
    for m in RE.finditer(text):
        rel = m.group('file')
        path = os.path.join(PANEL_DIR, rel)
        if not os.path.isfile(path):
            continue          # 外部/字体等相对路径找不到就跳过
        out.append((m, rel, m.group('ver'), md5_8(path)))
    return out


def main(argv):
    check_only = '--check' in argv
    with open(INDEX, encoding='utf-8') as f:
        text = f.read()
    changed = []
    new_text = text
    # 从后往前替换，避免前面的替换影响后面的偏移
    items = scan(text)
    for m, rel, cur, want in reversed(items):
        if cur == want:
            continue
        changed.append((rel, cur, want))
        new_text = new_text[:m.start('ver')] + want + new_text[m.end('ver'):]
    for rel, cur, want in sorted(changed):
        print(f'{rel}: {cur or "(空)"} -> {want}')
    if check_only:
        if changed:
            print('版本号不一致，请运行：python3 脚本/bump_assets.py', file=sys.stderr)
            return 1
        print('版本号全部一致')
        return 0
    if changed:
        with open(INDEX, 'w', encoding='utf-8') as f:
            f.write(new_text)
        print(f'已更新 {len(changed)} 个版本号')
    else:
        print('无需更新')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
