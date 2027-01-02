#!/usr/bin/env python3
"""nestbot 快捷更新器（服务器只留实例 + 运行代码，不带 .git / 开发目录）。

流程：
  1. 从 GitHub 下载最新「主仓 master」+「插件仓 main」tarball 到临时目录
     （也可用 --main-source / --plugin-source 指向本地目录，离线测试用）
  2. 把主仓的运行代码（core/delivery/db/platforms/transports/utils/web/ops/脚本… + 入口）
     同步到本机根目录（= 本脚本的上两级，/root/botnest）
  3. 调 `脚本/deploy_code.py` 把核心代码按实例类型（官方入口/NapCat 入口）同步到各实例
  4. 把插件仓里**实例已安装**的插件文件同步进 `<实例>/plugins/`：
     wordlib.py 的模板里用「依星」做占位 → 按实例 config.json 的 BOT_NAME 替换
  5. 重启 mybot-api + 主程序（多账号 mybot-all / 旧版 online-watch + 各 mybot-bot-<QQ>），打印结果

不进服务器的开发目录：tests/ docs/ dev/（整个跳过，不拷贝）。

用法（服务器上）：
    python3 脚本/updater.py            # 一键更新
    python3 脚本/updater.py --dry-run  # 只看会改哪些文件
    python3 脚本/updater.py --no-restart
本地离线测试：
    python3 脚本/updater.py --main-source D:\\Bdlxx\\botnest --plugin-source D:\\Bdlxx\\botnest\\.plugin-src
"""
import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import release_check  # noqa: E402
MAIN_URL = "https://codeload.github.com/Bdlxx/nestbot/tar.gz/refs/heads/master"
PLUGIN_URL = "https://codeload.github.com/Bdlxx/nestbot-Plugins/tar.gz/refs/heads/main"
MAIN_REPO = "Bdlxx/nestbot"
PLUGIN_REPO = "Bdlxx/nestbot-Plugins"

# 主仓里属于「运行代码」的目录 / 文件（tests docs dev 等开发信息不在内）
RUNTIME_DIRS = ("app", "assets", "core", "db", "delivery", "ops",
                "platforms", "searxng", "templates", "transports", "utils", "web", "脚本")
RUNTIME_FILES = ("main.py", "main_multi.py", "qqbot_main.py", "main_legacy.py", "qqbot_main_legacy.py",
                 "requirements.txt")
# 插件仓模板里词库默认触发词用「依星」占位；实例按 config.json 的 BOT_NAME 替换
BOT_NAME_TOKEN = "依星"


def _log(msg):
    print(msg, flush=True)


def _same(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def _copy(sp, dp):
    os.makedirs(os.path.dirname(dp) or ".", exist_ok=True)
    shutil.copyfile(sp, dp)


def _core_pkg_owner(rel):
    """`<name>_core/...` → 所属插件名 `<name>`（A-1：子包随所属插件部署，不单独自动装）。"""
    parts = str(rel or "").replace("\\", "/").split("/")
    if len(parts) >= 2 and parts[0].endswith("_core") and parts[0] != "_core":
        return parts[0][:-5]
    return ""


def _download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "nestbot-updater/1.0"})
    with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def _safe_members(tf, dest):
    """tar 成员路径校验（2027-01-02 审查：Python < 3.12 无 filter="data" 时的穿越防护）。"""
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


def _extract(tar_path, dest):
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(tar_path, "r:gz") as tf:
        members = _safe_members(tf, dest)
        try:
            tf.extractall(dest, members=members, filter="data")
        except TypeError:                      # Python < 3.12 无 filter 参数
            tf.extractall(dest, members=members)
    entries = [os.path.join(dest, x) for x in os.listdir(dest)]
    dirs = [e for e in entries if os.path.isdir(e)]
    return dirs[0] if len(dirs) == 1 else dest


def fetch_repo(url, workdir, name, local_dir=None):
    """返回仓库解出来的根目录。local_dir 给了就不下载。"""
    if local_dir:
        if not os.path.isdir(local_dir):
            raise SystemExit(f"本地目录不存在：{local_dir}")
        return local_dir
    tgz = os.path.join(workdir, name + ".tar.gz")
    _download(url, tgz)
    sub = os.path.join(workdir, name)
    os.makedirs(sub, exist_ok=True)
    return _extract(tgz, sub)


def sync_runtime(src, root, dry=False):
    """主仓运行代码 → root（服务器根）。返回改动相对路径列表。"""
    changed = []
    for name in RUNTIME_DIRS:
        s = os.path.join(src, name)
        if not os.path.isdir(s):
            continue
        for cur, dirs, files in os.walk(s):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                if f.endswith(".pyc"):
                    continue
                sp = os.path.join(cur, f)
                rel = os.path.relpath(sp, src)
                dp = os.path.join(root, rel)
                if _same(sp, dp):
                    continue
                changed.append(rel.replace("\\", "/"))
                if not dry:
                    _copy(sp, dp)
    for f in RUNTIME_FILES:
        sp = os.path.join(src, f)
        if not os.path.isfile(sp):
            continue
        dp = os.path.join(root, f)
        if _same(sp, dp):
            continue
        changed.append(f)
        if not dry:
            _copy(sp, dp)
    return sorted(changed)


def find_instances(root):
    """带 config.json 的目录 = 实例；RETIRED 跳过。支持旧布局 root/<QQ>/ 与新布局 root/accounts/<QQ>/。"""
    out = []
    dirs = [os.path.join(root, name) for name in sorted(os.listdir(root))]
    ad = os.path.join(root, "accounts")
    if os.path.isdir(ad):
        dirs += [os.path.join(ad, n) for n in sorted(os.listdir(ad))]
    for d in dirs:
        if not (os.path.isdir(d) and os.path.isfile(os.path.join(d, "config.json"))):
            continue
        try:
            import json
            with open(os.path.join(d, "config.json"), encoding="utf-8") as f:
                cfg = json.load(f) or {}
            if cfg.get("RETIRED"):
                continue
            out.append((d, str(cfg.get("BOT_NAME") or "")))
        except Exception:
            out.append((d, ""))
    return out


def is_multi_accounts(root):
    """新布局：root/accounts/<QQ>/config.json 存在 → 单进程多账号。"""
    ad = os.path.join(root, "accounts")
    try:
        for nm in os.listdir(ad):
            if os.path.isfile(os.path.join(ad, nm, "config.json")):
                return True
    except OSError:
        pass
    return False


def _deploy_plugins_shared(src_plugin, root, dry=False):
    """多账号模式：插件只有一份共享 root/plugins/（只更新本来就有的 .py；README 文档可新建）。

    docs/plugins/*.md 与 README.md 是「插件详情」页的 README 来源，会一起同步过去。
    """
    shared = os.path.join(root, "plugins")
    changed = []
    for cur, dirs, files in os.walk(src_plugin):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "data")]
        for f in files:
            sp = os.path.join(cur, f)
            rel = os.path.relpath(sp, src_plugin).replace("\\", "/")
            if f.endswith(".pyc") or f == ".gitignore":
                continue
            is_doc = (rel == "README.md" or rel.startswith("docs/plugins/"))
            if f.endswith(".md") and not is_doc:
                continue
            dp = os.path.join(shared, rel)
            if not is_doc and not os.path.isfile(dp):
                owner = _core_pkg_owner(rel)
                if not (owner and os.path.isfile(os.path.join(shared, owner + ".py"))):
                    continue
            if _same(sp, dp):
                continue
            changed.append("plugins/" + rel)
            if not dry:
                _copy(sp, dp)
    return sorted(changed)


def deploy_plugins(src_plugin, root, dry=False):
    """插件仓 → 各实例 plugins/（只更新实例本来就有的文件）。

    wordlib.py：模板里的「依星」→ 该实例 config.json 的 BOT_NAME（按实例校正 default）。
    多账号模式：写到共享 root/plugins/（同一份代码，账号用 PLUGINS 白名单 + 自己的 config）。
    """
    if is_multi_accounts(root):
        return _deploy_plugins_shared(src_plugin, root, dry)
    changed = []
    for inst, bot_name in find_instances(root):
        pdir = os.path.join(inst, "plugins")
        if not os.path.isdir(pdir):
            continue
        for cur, dirs, files in os.walk(src_plugin):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "data")]
            for f in files:
                if f.endswith((".pyc", ".md")) or f == ".gitignore":
                    continue
                sp = os.path.join(cur, f)
                rel = os.path.relpath(sp, src_plugin)
                dp = os.path.join(pdir, rel)
                if not os.path.isfile(dp):          # 没装过的插件不自动装
                    owner = _core_pkg_owner(rel)
                    if not (owner and os.path.isfile(os.path.join(pdir, owner + ".py"))):
                        continue
                if rel == "wordlib.py" and bot_name:
                    try:
                        with open(sp, encoding="utf-8") as fh:
                            data = fh.read().replace(BOT_NAME_TOKEN, bot_name)
                        with open(dp, encoding="utf-8") as fh:
                            old = fh.read()
                        if data == old:
                            continue
                        changed.append(f"{os.path.basename(inst)}/{rel}")
                        if not dry:
                            with open(dp, "w", encoding="utf-8", newline="") as fh:
                                fh.write(data)
                        continue
                    except Exception:
                        pass
                if _same(sp, dp):
                    continue
                changed.append(f"{os.path.basename(inst)}/{rel}")
                if not dry:
                    _copy(sp, dp)
    return sorted(changed)


def deploy_core(root, dry=False):
    """调现有 deploy_code.py 把核心目录按实例类型同步（官方/NapCat 入口分清楚）。"""
    if is_multi_accounts(root):
        _log("多账号模式：共享代码根，跳过 deploy_code（不再向实例拷 core/utils）")
        return True
    script = os.path.join(root, "脚本", "deploy_code.py")
    if not os.path.isfile(script):
        _log("⚠ 找不到 脚本/deploy_code.py，跳过核心同步")
        return False
    cmd = [sys.executable, script] + (["--dry-run"] if dry else [])
    _log("→ " + " ".join(cmd))
    return subprocess.run(cmd, cwd=root).returncode == 0


SYSTEMD_DIR = "/etc/systemd/system"


def _switch_to_single_service(root):
    """多账号：旧 mybot-api / online-watch 停用并 disable；给 mybot-all 写 --with-api drop-in。

    2026-12-27 单服务改造：新装由 install.sh 直接写 --with-api；存量服务器靠这里升级到位
    （只改代码不迁移的话，旧 mybot-api/online-watch 还会在跑，双份告警/抢 8080）。
    """
    for old in ("mybot-api", "online-watch"):
        try:
            subprocess.run(["systemctl", "disable", "--now", old],
                           capture_output=True, text=True)
        except Exception as e:
            _log(f"  [warn] 停用旧服务 {old} 失败: {type(e).__name__}: {e}")
    try:
        dropin_dir = os.path.join(SYSTEMD_DIR, "mybot-all.service.d")
        os.makedirs(dropin_dir, exist_ok=True)
        with open(os.path.join(dropin_dir, "with-api.conf"), "w", encoding="utf-8") as f:
            f.write("[Service]\nExecStart=\nExecStart="
                    f"{sys.executable} {root}/main_multi.py --root {root} --with-api\n")
    except Exception as e:
        _log(f"  [warn] 写 mybot-all --with-api drop-in 失败: {type(e).__name__}: {e}")
    try:
        subprocess.run(["systemctl", "daemon-reload"], capture_output=True, text=True)
    except Exception:
        pass


def restart_services(root, dry=False):
    """重启面板/监控 + 各 bot 单元（systemctl 不存在就跳过，比如本地 Windows）。"""
    if dry or not shutil.which("systemctl"):
        _log("（未重启：dry-run 或无 systemctl）")
        return []
    if is_multi_accounts(root):
        # 2026-12-27：掉线监控 + 网页面板都已并入主程序 main_multi（--with-api）
        # → 先把旧独立服务停掉 disable、补 --with-api drop-in，再只重启 mybot-all
        _switch_to_single_service(root)
        units = ["mybot-all"]
    else:
        units = ["mybot-api", "online-watch"]
        units += [f"mybot-bot-{os.path.basename(d)}" for d, _ in find_instances(root)]
    ok = []
    for u in units:
        r = subprocess.run(["systemctl", "restart", u], capture_output=True, text=True)
        _log(f"  systemctl restart {u}: {'ok' if r.returncode == 0 else r.stderr.strip()[:120]}")
        if r.returncode == 0:
            ok.append(u)
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser(description="nestbot 快捷更新器")
    ap.add_argument("--dry-run", action="store_true", help="只显示会改哪些文件，不写不重启")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--only-core", action="store_true", help="只更新主仓运行代码")
    ap.add_argument("--only-plugins", action="store_true", help="只更新插件")
    ap.add_argument("--main-source", help="用本地主仓目录代替 GitHub（测试用）")
    ap.add_argument("--plugin-source", help="用本地插件仓目录代替 GitHub（测试用）")
    ap.add_argument("--manifest", help="发布校验清单路径（默认 <root>/data/release-manifest.json）")
    ap.add_argument("--refresh-manifest", action="store_true",
                    help="拉最新分支并重新锁定清单（显式升级发布版本）")
    ap.add_argument("--allow-unpinned", action="store_true",
                    help="跳过发布清单校验（仅救急，不推荐）")
    ap.add_argument("--root", default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root)
    manifest_path = args.manifest or os.path.join(root, "data", "release-manifest.json")
    offline = bool(args.main_source or args.plugin_source)
    manifest = None
    if not offline:
        if os.path.isfile(manifest_path):
            manifest = release_check.load_manifest(manifest_path)
        if not manifest and not args.refresh_manifest and not args.allow_unpinned:
            raise SystemExit("✗ 缺少发布校验清单，拒绝滚动部署；"
                             "请先 `python3 脚本/release_check.py pin --out <manifest>` "
                             "或使用 --refresh-manifest / --allow-unpinned")
        if (manifest and not args.refresh_manifest and not args.allow_unpinned
                and not (manifest.get("main_sha") and manifest.get("plugins_sha"))):
            raise SystemExit("✗ 发布清单缺少 commit SHA；请 --refresh-manifest 重新锁定")
        main_url, plugin_url = MAIN_URL, PLUGIN_URL
        if args.refresh_manifest:
            # 刷新清单必须按 commit SHA 下载（codeload 的 .../refs/heads/<branch> 解出来目录名是
            # nestbot-master，拿不到 SHA；按 SHA 下载解出来是 nestbot-<sha>，build_manifest 才能记录）
            try:
                main_sha = release_check.latest_commit_sha(MAIN_REPO, "master")
                plugin_sha = release_check.latest_commit_sha(PLUGIN_REPO, "main")
            except Exception as e:
                raise SystemExit(f"✗ 获取最新 commit SHA 失败: {type(e).__name__}: {e}")
            main_url = f"https://codeload.github.com/{MAIN_REPO}/tar.gz/{main_sha}"
            plugin_url = f"https://codeload.github.com/{PLUGIN_REPO}/tar.gz/{plugin_sha}"
            _log(f"→ 刷新发布清单：main={main_sha[:12]} plugins={plugin_sha[:12]}")
        if manifest and not args.refresh_manifest:
            main_url = f"https://codeload.github.com/{MAIN_REPO}/tar.gz/{manifest['main_sha']}"
            plugin_url = f"https://codeload.github.com/{PLUGIN_REPO}/tar.gz/{manifest['plugins_sha']}"
            _log(f"→ 按发布清单锁定版本：main={manifest['main_sha'][:12]} "
                 f"plugins={manifest['plugins_sha'][:12]}")
    with tempfile.TemporaryDirectory(prefix="nestbot-updater-") as tmp:
        main_src = None
        plugin_src = None
        if not args.only_plugins:
            _log("→ 获取主仓…")
            main_src = fetch_repo(main_url if not offline else MAIN_URL, tmp, "main", args.main_source)
        if not args.only_core:
            _log("→ 获取插件仓…")
            plugin_src = fetch_repo(plugin_url if not offline else PLUGIN_URL, tmp, "plugins", args.plugin_source)
        if manifest and not args.refresh_manifest and not args.allow_unpinned:
            problems = release_check.verify_manifest(manifest, main_src, plugin_src)
            if problems:
                for p in problems:
                    _log("✗ " + p)
                raise SystemExit("✗ 发布清单校验失败，已中止部署（未修改任何文件）")
            _log("✓ 发布清单校验通过")
        elif args.refresh_manifest and not offline:
            if main_src and plugin_src:
                new_m = release_check.build_manifest(main_src, plugin_src)
                release_check.write_manifest(manifest_path, new_m)
                _log(f"→ 已刷新发布清单：main={new_m['main_sha'][:12]} "
                     f"plugins={new_m['plugins_sha'][:12]}")
            else:
                _log("⚠ 仅同步单仓（--only-core/--only-plugins），未刷新发布清单")

        if main_src:
            changed = sync_runtime(main_src, root, dry=args.dry_run)
            _log(f"主仓运行代码：{len(changed)} 个文件有变化")
            for c in changed[:80]:
                _log("   " + c)
            if len(changed) > 80:
                _log(f"   … 还有 {len(changed) - 80} 个")
            if not args.dry_run and not deploy_core(root, dry=False):
                _log("✗ 核心同步失败")
                return 1
        if plugin_src:
            changed = deploy_plugins(plugin_src, root, dry=args.dry_run)
            _log(f"插件：{len(changed)} 个文件有变化")
            for c in changed[:80]:
                _log("   " + c)
            if len(changed) > 80:
                _log(f"   … 还有 {len(changed) - 80} 个")

    if not args.no_restart and not args.dry_run:
        _log("→ 重启服务…")
        restart_services(root, dry=False)
    _log("✅ 完成" if not args.dry_run else "（dry-run，未修改任何文件）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
