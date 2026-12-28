"""openid ↔ QQ号 / group_openid ↔ QQ群号 的绑定表

为什么需要
----------
QQ 开放平台的用户/群标识都是 openid，而老插件的世界全是 QQ 号：
签到数据、结婚、头像 `qlogo.cn`、面板群卡片、主人/管理员判断、`get_group_member_list`…
没有绑定，官方实例里看到的全是 32 位十六进制串。

设计
----
- `data/qq_bindings.json` 存两份映射：
  users  : {openid: {qq, nickname, bound_at}}
  groups : {group_openid: {group_id, name, owner_openid, bound_at, members}}
- 绑定成功后，**事件进入插件链之前**把 `user_id`/`group_id` 换成 QQ 号/群号；
  发送时发送桥再反查回 openid 调官方接口。这样插件看到的是 QQ 号，传输层仍是 openid。
- 一个 QQ 号只能绑一个 openid，一个群号只能绑一个 group_openid（防止冒名/串群）。
- 群成员表只记「在这个群说过话且已绑定」的人，供排行/结婚等插件做昵称回退。

文件是纯数据，不含密钥；原子写。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Optional

QQ_RE = re.compile(r"^\d{5,12}$")


class BindingStore:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self.users: dict[str, dict] = {}
        self.groups: dict[str, dict] = {}
        # 主动 /解绑QQ 的 openid：自动绑定必须先停用它，直到 /绑定QQ 手动重绑。
        self.auto_bind_off: dict[str, int] = {}
        self._last_member_save = 0.0
        self.load()

    # ---------------- 持久化 ----------------
    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f) or {}
        except Exception:
            data = {}
        with self._lock:
            self.users = {str(k): dict(v) for k, v in (data.get("users") or {}).items()
                          if isinstance(v, dict)}
            self.groups = {}
            for k, v in (data.get("groups") or {}).items():
                if not isinstance(v, dict):
                    continue
                v = dict(v)
                v["members"] = {str(mk): dict(mv) for mk, mv in (v.get("members") or {}).items()
                                if isinstance(mv, dict)}
                self.groups[str(k)] = v
            raw_off = data.get("auto_bind_off") or {}
            self.auto_bind_off = ({str(k): int(v) for k, v in raw_off.items()}
                                  if isinstance(raw_off, dict) else {})

    def save(self) -> None:
        with self._lock:
            data = {"version": 1, "users": self.users, "groups": self.groups,
                    "auto_bind_off": self.auto_bind_off}
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)

    # ---------------- 用户 ----------------
    def get_user(self, openid: str) -> Optional[dict]:
        with self._lock:
            u = self.users.get(str(openid))
            return dict(u) if u else None

    def user_openid(self, qq) -> str:
        qq = str(qq).strip()
        with self._lock:
            for oid, u in self.users.items():
                if str(u.get("qq") or "") == qq:
                    return oid
        return ""

    def bind_user(self, openid: str, qq: str, nickname: str = "",
                  *, replace: bool = False) -> tuple[bool, str]:
        """绑定 openid→QQ。

        replace=True 只给**已通过官方 @ / 双源内容配对验证**的自动绑定用：
        QQ 官方偶尔会给同一个 QQ 发新的 openid（旧绑定成了悬空记录）；这时让
        新 openid 接管这个 QQ，删掉旧的 users 记录。手动 /绑定QQ 仍然拒绝重复 QQ，
        防止随便填别人的 QQ 号抢绑定。
        """
        openid, qq = str(openid).strip(), str(qq).strip()
        if not QQ_RE.match(qq):
            return False, "QQ 号必须是 5~12 位纯数字"
        with self._lock:
            other = self.user_openid(qq)
            if other and other != openid:
                if not replace:
                    return False, "这个 QQ 号已经绑定到另一个账号了；如确属本人，请让主人先解绑"
                self.users.pop(other, None)
            self.users[openid] = {
                "qq": qq,
                "nickname": str(nickname or ""),
                "bound_at": int(time.time()),
            }
            self.save()
        return True, f"已绑定 QQ {qq}"

    def unbind_user(self, openid: str) -> bool:
        with self._lock:
            if str(openid) in self.users:
                self.users.pop(str(openid), None)
                # 主动解绑也要停掉自动绑回，否则下一条消息就会被双源配对/真@再次绑上。
                self.auto_bind_off[str(openid)] = int(time.time())
                self.save()
                return True
        return False

    def auto_bind_disabled(self, openid: str) -> bool:
        """是否被 /解绑QQ 主动停用了自动绑定（直到手动 /绑定QQ）。"""
        with self._lock:
            return str(openid) in self.auto_bind_off

    def clear_auto_bind_off(self, openid: str) -> None:
        with self._lock:
            if self.auto_bind_off.pop(str(openid), None) is not None:
                self.save()

    # ---------------- 群 ----------------
    def get_group(self, group_openid: str) -> Optional[dict]:
        with self._lock:
            g = self.groups.get(str(group_openid))
            if not g:
                return None
            out = dict(g)
            out["members"] = dict(g.get("members") or {})
            return out

    def group_openid(self, group_id) -> str:
        gid = str(group_id).strip()
        with self._lock:
            for oid, g in self.groups.items():
                if str(g.get("group_id") or "") == gid:
                    return oid
        return ""

    def bind_group(self, group_openid: str, group_id: str, name: str = "") -> tuple[bool, str]:
        group_openid, group_id = str(group_openid).strip(), str(group_id).strip()
        if not QQ_RE.match(group_id):
            return False, "群号必须是 5~12 位纯数字"
        with self._lock:
            other = self.group_openid(group_id)
            if other and other != group_openid:
                return False, "这个群号已经绑定到另一个群了；如确属本群，请让主人先解绑"
            cur = self.groups.get(group_openid) or {}
            cur.update({
                "group_id": group_id,
                "name": str(name or cur.get("name") or f"群 {group_id}"),
                "bound_at": int(time.time()),
            })
            cur.setdefault("owner_openid", "")
            cur.setdefault("members", {})
            self.groups[group_openid] = cur
            self.save()
        return True, f"本群已绑定群号 {group_id}"

    def unbind_group(self, group_openid: str) -> bool:
        with self._lock:
            if str(group_openid) in self.groups:
                self.groups.pop(str(group_openid), None)
                self.save()
                return True
        return False

    def set_owner(self, group_openid: str, owner_openid: str) -> None:
        """记录「把机器人拉进群的人」，用来允许他绑定群号。"""
        if not owner_openid:
            return
        with self._lock:
            g = self.groups.get(str(group_openid)) or {}
            if g.get("owner_openid") == owner_openid:
                return
            g["owner_openid"] = str(owner_openid)
            g.setdefault("members", {})
            self.groups[str(group_openid)] = g
            self.save()

    def touch_member(self, group_openid: str, user_openid: str,
                     qq: str = "", nickname: str = "") -> None:
        """记住群成员（只记已绑定/已见过的人），写盘最多 30 秒一次。"""
        with self._lock:
            g = self.groups.get(str(group_openid)) or {}
            members = g.setdefault("members", {})
            cur = members.get(str(user_openid)) or {}
            cur["last_seen"] = int(time.time())
            if qq:
                cur["qq"] = str(qq)
            if nickname:
                cur["nickname"] = str(nickname)
            members[str(user_openid)] = cur
            if group_openid not in self.groups:
                g.setdefault("owner_openid", "")
                self.groups[str(group_openid)] = g
            now = time.time()
            if now - self._last_member_save >= 30:
                self._last_member_save = now
                self.save()

    def members(self, group_openid: str) -> list[dict]:
        g = self.get_group(group_openid) or {}
        out = []
        for oid, m in (g.get("members") or {}).items():
            if m.get("qq"):
                out.append({"user_id": str(m["qq"]), "nickname": str(m.get("nickname") or ""),
                            "openid": oid})
        return out

    # ---------------- 展示 ----------------
    def summary(self) -> dict:
        with self._lock:
            return {
                "users": [{"openid": o, **u} for o, u in self.users.items()],
                "groups": [{"group_openid": o,
                            "group_id": str(g.get("group_id") or ""),
                            "name": str(g.get("name") or ""),
                            "owner_openid": str(g.get("owner_openid") or ""),
                            "bound": bool(g.get("group_id")),
                            "members": len(g.get("members") or {})}
                           for o, g in self.groups.items()],
            }
