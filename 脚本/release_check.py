#!/usr/bin/env python3
"""发布校验清单（P2-6）：锁定主仓/插件仓 commit SHA + 关键文件 SHA256。

清单存在服务器 `/root/botnest/data/release-manifest.json`（服务器本地，不进 tarball，
避免「清单要包含自身校验和」的鸡生蛋问题）。updater.py 默认按清单里的 SHA 下载
codeload tarball 并逐文件核对哈希；只有显式 `--refresh-manifest` 才更新到最新分支。

用法：
    python3 脚本/release_check.py build --main-src <解压目录> --plugin-src <解压目录> --out <清单路径>
    python3 脚本/release_check.py verify --manifest <清单路径> --main-src <dir> --plugin-src <dir>
    python3 脚本/release_check.py pin --out <清单路径>   # 从 GitHub API 取最新分支 SHA 并下载核验生成
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile
import tempfile
import time
import urllib.request

MAIN_REPO = "Bdlxx/nestbot"
PLUGIN_REPO = "Bdlxx/nestbot-Plugins"
# 运行/部署范围（与 updater.py 的 RUNTIME_DIRS/RUNTIME_FILES 保持一致）。
# 2027-01-02 审查：清单原来只列 8 个主仓文件，core/transports/delivery/utils 等大部分运行代码
# 没有 SHA 校验，与「逐文件 SHA256 锁定」的承诺不符。现在 build_manifest 会收集以下目录里的
# **所有**文件 + 入口文件；MAIN_FILES/PLUGIN_FILES 仍保留作为「必须存在」的基线清单。
RUNTIME_DIRS = ("app", "assets", "core", "db", "delivery", "ops",
                "platforms", "searxng", "templates", "transports", "utils", "web", "脚本")
RUNTIME_FILES = ("main.py", "main_multi.py", "qqbot_main.py", "main_legacy.py",
                 "qqbot_main_legacy.py", "requirements.txt")
_EXCL_DIRS = {".git", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", "registry"}
_EXCL_SUFFIX = (".pyc", ".pyo", ".tmp", ".log", ".swp")
_PLUGIN_EXCL_DIRS = {".git", "__pycache__", "tests", ".github", "data"}

MAIN_FILES = ("main.py", "main_multi.py", "web/api.py", "utils/api.py",
              "utils/img_host.py", "platforms/qq_official.py",
              "脚本/updater.py", "脚本/release_check.py", "requirements.txt")
PLUGIN_FILES = ("pseudo_persona.py", "music_parser.py", "jm_downloader.py",
                "marry.py", "wordlib.py", "haruka.py", "video_parser.py",
                "pseudo_persona_core/__init__.py", "pseudo_persona_core/state.py",
                "pseudo_persona_core/prompts.py", "pseudo_persona_core/search.py",
                "pseudo_persona_core/models.py", "pseudo_persona_core/config.py",
                "pseudo_persona_core/memory.py", "pseudo_persona_core/media.py",
                "pseudo_persona_core/notify.py", "pseudo_persona_core/events.py",
                "pseudo_persona_core/favor.py", "pseudo_persona_core/session.py",
                "pseudo_persona_core/policy.py", "pseudo_persona_core/commands.py")
_SHA_RE = re.compile(r"-?([0-9a-f]{40})$")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, dest, timeout=180):
    req = urllib.request.Request(url, headers={"User-Agent": "nestbot-release-check/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            f.write(chunk)


def latest_commit_sha(repo, branch):
    url = f"https://api.github.com/repos/{repo}/commits/{branch}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "nestbot-release-check/1.0", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return str(json.load(r)["sha"])


def _safe_members(tf, dest):
    """校验 tar 成员：拒绝绝对路径 / ``..`` 穿越 / 设备文件 / 指向包外的链接。

    2027-01-02 审查：Python < 3.12 没有 ``filter="data"`` 时直接 extractall 可被
    路径穿越写任意文件；这里自己校验一遍（两个版本都走）。
    """
    dest_abs = os.path.abspath(dest)
    members = tf.getmembers()
    for m in members:
        name = str(m.name or "").replace("\\", "/")
        target = os.path.abspath(os.path.join(dest_abs, name))
        if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
            raise ValueError(f"tar 路径越界: {m.name!r}")
        if m.ischr() or m.isblk() or m.isfifo() or m.isdev():
            raise ValueError(f"tar 含特殊设备文件: {m.name!r}")
        if m.issym() or m.islnk():
            base = os.path.dirname(target) if m.issym() else dest_abs
            link = os.path.abspath(os.path.join(base, str(m.linkname or "")))
            if not (link == dest_abs or link.startswith(dest_abs + os.sep)):
                raise ValueError(f"tar 链接越界: {m.name!r} -> {m.linkname!r}")
    return members


def extract_tarball(tar_path, dest):
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(tar_path, "r:gz") as tf:
        members = _safe_members(tf, dest)
        try:
            tf.extractall(dest, members=members, filter="data")
        except TypeError:                      # Python < 3.12 无 filter 参数
            tf.extractall(dest, members=members)
    dirs = [os.path.join(dest, x) for x in os.listdir(dest)
            if os.path.isdir(os.path.join(dest, x))]
    return dirs[0] if len(dirs) == 1 else dest


def commit_sha_of_dir(path):
    m = _SHA_RE.search(os.path.basename(os.path.abspath(path)))
    return m.group(1) if m else ""


def file_hashes(root, rels):
    out = {}
    for rel in rels:
        p = os.path.join(root, rel.replace("/", os.sep))
        out[rel] = sha256_file(p) if os.path.isfile(p) else None
    return out


def runtime_files(main_src):
    """主仓运行/部署范围内的全部文件（相对路径，posix）——清单逐文件覆盖用。"""
    out = set()
    for d in RUNTIME_DIRS:
        base = os.path.join(main_src, d)
        if not os.path.isdir(base):
            continue
        for cur, dirs, files in os.walk(base):
            dirs[:] = sorted(x for x in dirs if x not in _EXCL_DIRS)
            for fn in sorted(files):
                if fn.endswith(_EXCL_SUFFIX):
                    continue
                p = os.path.join(cur, fn)
                out.add(os.path.relpath(p, main_src).replace(os.sep, "/"))
    for f in RUNTIME_FILES:
        if os.path.isfile(os.path.join(main_src, f)):
            out.add(f)
    return sorted(out)


def plugin_files_of(plugin_src):
    """插件仓里会被部署的文件：*.py、README.md、docs/plugins/*.md（tests 不部署）。"""
    out = set()
    for cur, dirs, files in os.walk(plugin_src):
        dirs[:] = sorted(x for x in dirs if x not in _PLUGIN_EXCL_DIRS)
        for fn in sorted(files):
            if fn.endswith((".pyc", ".pyo")) or fn == ".gitignore":
                continue
            p = os.path.join(cur, fn)
            rel = os.path.relpath(p, plugin_src).replace(os.sep, "/")
            if fn.endswith(".py") or rel == "README.md" or rel.startswith("docs/plugins/"):
                out.add(rel)
    return sorted(out)


def build_manifest(main_src, plugin_src):
    main_rels = sorted(set(runtime_files(main_src)) | set(MAIN_FILES))
    plugin_rels = sorted(set(plugin_files_of(plugin_src)) | set(PLUGIN_FILES))
    m = {
        "version": 1,
        "created_at": int(time.time()),
        "main_sha": commit_sha_of_dir(main_src),
        "plugins_sha": commit_sha_of_dir(plugin_src),
        "main_files": file_hashes(main_src, main_rels),
        "plugin_files": file_hashes(plugin_src, plugin_rels),
    }
    missing = [k for k, v in list(m["main_files"].items()) + list(m["plugin_files"].items()) if v is None]
    if missing:
        raise RuntimeError("清单缺少文件：" + ", ".join(missing))
    return m


def write_manifest(path, manifest):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def load_manifest(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f) or {}


def verify_manifest(manifest, main_src=None, plugin_src=None, *, strict_sha=True):
    """返回不匹配项列表；空列表 = 通过。"""
    problems = []
    if strict_sha:
        for key, src in (("main_sha", main_src), ("plugins_sha", plugin_src)):
            expected = str(manifest.get(key) or "")
            if src and expected:
                actual = commit_sha_of_dir(src)
                if actual and actual != expected:
                    problems.append(f"{key}: 清单 {expected[:12]} != 下载 {actual[:12]}")
    for label, src, key in (("主仓", main_src, "main_files"),
                            ("插件仓", plugin_src, "plugin_files")):
        if not src:
            continue
        for rel, expected in (manifest.get(key) or {}).items():
            p = os.path.join(src, rel.replace("/", os.sep))
            actual = sha256_file(p) if os.path.isfile(p) else None
            if not expected or actual != expected:
                problems.append(f"{label} {rel}: SHA256 不匹配")
    return problems


def pin(out_path):
    """从 GitHub 取当前分支 SHA，按 SHA 下载 tarball 并生成清单。"""
    main_sha = latest_commit_sha(MAIN_REPO, "master")
    plugin_sha = latest_commit_sha(PLUGIN_REPO, "main")
    with tempfile.TemporaryDirectory(prefix="nestbot-pin-") as tmp:
        mt = os.path.join(tmp, "main.tar.gz")
        pt = os.path.join(tmp, "plugins.tar.gz")
        download(f"https://codeload.github.com/{MAIN_REPO}/tar.gz/{main_sha}", mt)
        download(f"https://codeload.github.com/{PLUGIN_REPO}/tar.gz/{plugin_sha}", pt)
        ms = extract_tarball(mt, os.path.join(tmp, "m"))
        ps = extract_tarball(pt, os.path.join(tmp, "p"))
        manifest = build_manifest(ms, ps)
    write_manifest(out_path, manifest)
    return manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description="nestbot 发布校验清单")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--main-src", required=True)
    b.add_argument("--plugin-src", required=True)
    b.add_argument("--out", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--manifest", required=True)
    v.add_argument("--main-src")
    v.add_argument("--plugin-src")
    p = sub.add_parser("pin")
    p.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "build":
        m = build_manifest(args.main_src, args.plugin_src)
        write_manifest(args.out, m)
        print(f"清单已写入 {args.out} main={m['main_sha'][:12]} plugins={m['plugins_sha'][:12]}")
        return 0
    if args.cmd == "pin":
        m = pin(args.out)
        print(f"已锁定 {args.out} main={m['main_sha'][:12]} plugins={m['plugins_sha'][:12]}")
        return 0
    problems = verify_manifest(load_manifest(args.manifest), args.main_src, args.plugin_src)
    if problems:
        for x in problems:
            print("✗ " + x)
        return 1
    print("✓ 发布清单校验通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
