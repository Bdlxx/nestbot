"""插件收线程异步守卫（静态 AST 扫描）。

目标：`handle()` / registry 指令回调 在收线程上跑，同步可达的调用链里不能有
`requests.*` / `time.sleep` / `subprocess.*` 这类阻塞调用（要放 daemon 后台线程）。

扫描：模块内 `handle` + 所有传给 `.register(...)` 的函数为根，沿着**同步**调用走；
`Thread(target=...)` 里的目标 / 嵌套 def 体内的调用不算同步可达。

两个已论证的「字面参数」假阳性（静态看不出实参为空，运行时不会调用）放在 WHITELIST：
  - haruka `_img_size`：只在 `_cmd_test → _markdown_push(images=None)` 这条同步链上；
    `_markdown_push` 的 images 为空时不会调 `_img_tag`。真正带图的调用都在轮询线程里。
  - marry `_public_avatar`：`_cmd_enable → _reply → _send_marry_card(avatar_url="")`
    时 avatar_url 为空不会调。带 avatar 的 `_send_marry_card` 调用都在已异步化的
    handle_marriage / handle_my_object 里。
"""
import ast
import os
import unittest
from collections import deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, ".plugin-src")
FILES = ["pseudo_persona.py", "haruka.py", "wordlib.py", "video_parser.py",
         "jm_downloader.py", "music_parser.py", "marry.py"]
PATTERNS = ("requests.", "time.sleep", "subprocess.", "urlopen", "httpx",
            "socket.", "os.system", "shutil.")
WHITELIST = {("haruka.py", "_img_size"), ("marry.py", "_public_avatar")}


def _calls_of(node):
    out = set()

    def walk(n):
        for ch in ast.iter_child_nodes(n):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(ch, ast.Call):
                f = ch.func
                if isinstance(f, ast.Name):
                    out.add(f.id)
                elif isinstance(f, ast.Attribute):
                    v = f.value
                    if isinstance(v, ast.Name):
                        out.add(v.id + "." + f.attr)
                    else:
                        out.add(f.attr)
            walk(ch)
    walk(node)
    return out


def sync_blockers(src):
    tree = ast.parse(src)
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for n in tree.body:
        if isinstance(n, ast.ClassDef):
            for m in n.body:
                if isinstance(m, ast.FunctionDef):
                    funcs[n.name + "." + m.name] = m
    cm = {k: _calls_of(v) for k, v in funcs.items()}
    roots = set()
    if "handle" in funcs:
        roots.add("handle")
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "register":
            for a in list(n.args) + [k.value for k in n.keywords]:
                if isinstance(a, ast.Name) and a.id in funcs:
                    roots.add(a.id)
    seen = set(roots)
    q = deque(roots)
    while q:
        cur = q.popleft()
        for c in cm.get(cur, ()):
            tgt = c if c in funcs else next((k for k in funcs if k.endswith("." + c)), None)
            if tgt and tgt not in seen:
                seen.add(tgt)
                q.append(tgt)
    flags = set()
    for k in seen:
        for c in cm.get(k, ()):
            if any(p in c for p in PATTERNS):
                flags.add(k)
    return flags


class PluginHandleThreadGuardTest(unittest.TestCase):
    def test_no_blocking_calls_on_sync_handle_path(self):
        for fn in FILES:
            with self.subTest(plugin=fn):
                with open(os.path.join(SRC, fn), encoding="utf-8") as fh:
                    src = fh.read()
                flags = sync_blockers(src)
                unexpected = {f for f in flags if (fn, f) not in WHITELIST}
                self.assertEqual(set(), unexpected,
                                 f"{fn}: 收线程同步路径上出现阻塞调用 {unexpected}；请改后台线程")

    def test_whitelist_still_descriptive(self):
        """白名单里的函数如果不再被标记（已改异步/删了），把白名单清理掉。"""
        for fn, name in WHITELIST:
            with open(os.path.join(SRC, fn), encoding="utf-8") as fh:
                    src = fh.read()
            self.assertIn(name, sync_blockers(src), f"白名单已过期：{fn} {name}")

    def test_spawn_helpers_exist(self):
        for fn in ("music_parser.py", "wordlib.py", "marry.py"):
            with open(os.path.join(SRC, fn), encoding="utf-8") as fh:
                    src = fh.read()
            self.assertIn("def _spawn(", src, f"{fn} 应有 _spawn 后台线程入口")


if __name__ == "__main__":
    unittest.main()
