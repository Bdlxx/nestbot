#!/usr/bin/env python3
"""把「面板里真正会出现的字」单独切一份小字体（每个字重一个文件）。

背景：HarmonyOS Sans 的切片是按 256 个码位一片切的（`.scratch/fonttry/build_fonts.py`），
首屏只有 90 来个汉字时，却会把 87 个分片（≈3.3 MB）全拉下来 —— 因为汉字分散在 79 个
不同的 256 块里，每块都要整文件下载。

做法：从源码（面板页面、插件 schema 文案、实例插件副本）里收集所有会出现在界面上的
汉字/中文标点，单独切一份 `hssc-ui-<weight>.woff2`（约 600~1500 字），并把它的
@font-face 规则放在 `harmonyos.css` **最前面**（同一 family 下先声明的先命中）。
原来的 256 分片全部保留：没被这份子集覆盖的字（群名、用户内容里的生僻字）仍然会落到
分片文件上，观感一致，只是那种字才会多拉文件。

用法：
    python3 脚本/build_ui_fonts.py            # 生成 + 改写 harmonyos.css
    python3 脚本/build_ui_fonts.py --dry-run  # 只看字符数与将生成的文件大小
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_DIR = os.path.join(ROOT, 'web/panel/fonts/harmonyos')
CSS = os.path.join(ROOT, 'web/panel/fonts/harmonyos.css')
# fenv 里的 pyftsubset 脚本 shebang 还是旧路径（/root/mybot2），直接用 venv 的 python -m
PYFT_PY = os.path.join(ROOT, '.scratch/fonttry/fenv/bin/python')
SRC = {
    400: os.path.join(ROOT, '.scratch/fonttry/HarmonyOS_Sans_SC_Regular.ttf'),
    500: os.path.join(ROOT, '.scratch/fonttry/HarmonyOS_Sans_SC_Medium.ttf'),
    700: os.path.join(ROOT, '.scratch/fonttry/HarmonyOS_Sans_SC_Bold.ttf'),
}
MARK_BEGIN = '/* >>> ui-subset（脚本/build_ui_fonts.py 生成，勿手改） */'
MARK_END = '/* <<< ui-subset */'

# 会出现在面板界面上的文案来源
SOURCES = [
    'web/ui_pages.py', 'web/panel_pages.py', 'web/config_schema.py', 'web/api.py',
    'web/panel/panel.js', 'web/panel/cfg_form.js', 'web/panel/index.html',
    'web/index.html', 'main.py', 'utils/group_status.py', 'utils/textcmd.py',
]
INSTANCE_GLOB = '740979632/plugins'
KEEP = [(0x20, 0x7E), (0x2000, 0x206F), (0x3000, 0x303F), (0xFF00, 0xFFEF),
        (0x2100, 0x214F), (0x2190, 0x21FF), (0x25A0, 0x25FF), (0x2600, 0x27BF)]


def collect_chars():
    """→ 排序后的码位集合（面板文案里出现过的中文/标点 + 常用 ASCII 与符号）"""
    codes = set()
    for a, b in KEEP:
        codes.update(range(a, b + 1))
    paths = [os.path.join(ROOT, p) for p in SOURCES]
    inst = os.path.join(ROOT, INSTANCE_GLOB)
    if os.path.isdir(inst):
        for dirpath, _dirs, files in os.walk(inst):
            for name in files:
                if name.endswith('.py'):
                    paths.append(os.path.join(dirpath, name))
    for path in paths:
        if not os.path.isfile(path):
            continue
        with open(path, encoding='utf-8', errors='ignore') as f:
            text = f.read()
        for ch in text:
            o = ord(ch)
            if (0x4E00 <= o <= 0x9FFF) or (0x3400 <= o <= 0x4DBF) \
                    or (0x3040 <= o <= 0x30FF) or (0x2E80 <= o <= 0x2EFF):
                codes.add(o)
    return sorted(codes)


def to_ranges(codes):
    """码位集合 → [(start, end)]，用于 unicode-range 与 --unicodes"""
    out = []
    for c in codes:
        if out and c == out[-1][1] + 1:
            out[-1] = (out[-1][0], c)
        else:
            out.append((c, c))
    return out


def build(dry_run=False):
    codes = collect_chars()
    ranges = to_ranges(codes)
    uni = ','.join(f'U+{a:04X}-{b:04X}' if a != b else f'U+{a:04X}' for a, b in ranges)
    cjk = sum(1 for c in codes if 0x4E00 <= c <= 0x9FFF)
    print(f'字符集：{len(codes)} 个码位（其中汉字 {cjk}），unicode-range 段数 {len(ranges)}')
    if dry_run:
        return 0
    os.makedirs(FONT_DIR, exist_ok=True)
    rules, total = [], 0
    for weight, src in SRC.items():
        out = os.path.join(FONT_DIR, f'hssc-ui-{weight}.woff2')
        subprocess.run([PYFT_PY, '-m', 'fontTools.subset', src, f'--unicodes={uni}', '--flavor=woff2',
                        f'--output-file={out}', '--layout-features=*',
                        '--drop-tables+=DSIG'], check=True, capture_output=True)
        size = os.path.getsize(out)
        total += size
        print(f'  hssc-ui-{weight}.woff2  {size / 1024:.0f} KB')
        rng = uni
        rules.append(f'@font-face{{font-family:"HarmonyOS Sans SC";font-style:normal;'
                     f'font-weight:{weight};font-display:swap;'
                     f'src:url("harmonyos/hssc-ui-{weight}.woff2") format("woff2");'
                     f'unicode-range:{rng}}}')
    # 600 复用 Bold（面板大量使用 600）
    rules.append(rules[2].replace('font-weight:700', 'font-weight:600')
                 .replace('hssc-ui-700', 'hssc-ui-700'))
    block = MARK_BEGIN + '\n' + '\n'.join(rules) + '\n' + MARK_END
    with open(CSS, encoding='utf-8') as f:
        css = f.read()
    # 必须放在**最后**：同一 family 下多个 face 都能渲染某个字时，
    # 后声明的生效（实测：放最前面时浏览器仍然去拉 256 分片）。
    if MARK_BEGIN in css and MARK_END in css:
        css = re.sub(re.escape(MARK_BEGIN) + r'.*?' + re.escape(MARK_END) + r'\n?', block + '\n',
                     css, flags=re.S)
    else:
        css = css.rstrip('\n') + '\n' + block + '\n'
    with open(CSS, 'w', encoding='utf-8') as f:
        f.write(css)
    print(f'共 {total / 1024:.0f} KB；已写入 {os.path.relpath(CSS, ROOT)}（规则 {len(rules)} 条）')
    return 0


if __name__ == '__main__':
    sys.exit(build('--dry-run' in sys.argv[1:]))
