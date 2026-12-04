# -*- coding: utf-8 -*-
"""官方机器人群号自动绑定：候选群 → 内容匹配 → 一次性校验码。

流程（越来越"重"，能早停就早停）
--------------------------------
1. 候选群：同机 NapCat 机器人里有「官方机器人 QQ 号」的群（官方机器人通常只在一两个群）。
2. 候选唯一 → 直接绑（零打扰）。
3. 候选多个 → 用触发消息本身对号：候选群最近消息里找同一段文字，唯一命中才绑（零打扰）。
4. 还对不上 → 官方机器人在群里发一条一次性校验码，等任意一台 NapCat 机器人"看到"它
   （按群号唯一定位），绑定后**立刻撤回**校验消息。

安全边界
--------
- 任何一步不唯一（候选/内容/校验码命中多个群）都不绑，交给手输 `/绑定群号`。
- 匹配用"包含 + 时间窗"；内容太短（默认 <2 字）不参与内容匹配，避免"？""1"这种误绑。
- 每个群 openid 默认 10 分钟最多尝试一次（`throttle_sec`），失败不刷屏。
- 全程只依赖 probe 的只读接口 + 两个回调（send_token / bind / recall），便于离线测试。
"""

import secrets
import threading
import time


class AutoBinder:
    def __init__(self, probe, official_qq, *, log=print, min_len=2, window_sec=600,
                 poll_interval=2.0, poll_timeout=45, throttle_sec=600,
                 max_tries=3, user_window_sec=120, token_text=None):
        self.probe = probe
        self.official_qq = str(official_qq or "").strip()
        self._log = log
        self.min_len = max(1, int(min_len))
        self.window_sec = max(30, int(window_sec))
        self.poll_interval = max(0.5, float(poll_interval))
        self.poll_timeout = max(5, int(poll_timeout))
        self.throttle_sec = max(0, int(throttle_sec))
        self.max_tries = max(1, int(max_tries))
        self.user_window_sec = max(30, int(user_window_sec))
        self.token_text = token_text or (lambda code: f"绑定校验 {code}")
        self._last_try: dict[str, float] = {}
        self._fail_count: dict[str, int] = {}
        self._lock = threading.Lock()

    # ---------------- 节流 ----------------
    def should_try(self, group_openid, now=None):
        now = time.time() if now is None else now
        key = str(group_openid or "")
        with self._lock:
            fails = int(self._fail_count.get(key, 0))
            if fails >= self.max_tries:
                return False                 # 连续失败太多次：交给手动绑定，别再往群里发码
            wait = self.throttle_sec * (2 ** min(fails, 3))   # 1x / 2x / 4x / 8x 退避
            last = self._last_try.get(key, 0.0)
            if now - last < wait:
                return False
            self._last_try[key] = now
            if len(self._last_try) > 500:
                cut = now - self.throttle_sec
                self._last_try = {k: v for k, v in self._last_try.items() if v >= cut}
            return True

    def note_result(self, group_openid, ok):
        """记录一轮尝试结果：成功清空失败计数，失败累加（影响下次退避/是否继续试）。"""
        key = str(group_openid or "")
        with self._lock:
            if ok:
                self._fail_count.pop(key, None)
            else:
                self._fail_count[key] = int(self._fail_count.get(key, 0)) + 1

    # ---------------- 主流程 ----------------
    def try_bind(self, *, group_openid, trigger_text="", send_token, bind,
                 recall=None, now=None):
        """尝试自动绑定。返回 {ok, reason?, group_id?, name?, method?, inst_name?}。"""
        now = time.time() if now is None else now
        if self.official_qq:
            # 知道官方 QQ 号 → 先缩候选；查不到就**别发校验码**（probe 挂了不该往群里刷消息）
            try:
                candidates = self.probe.candidates(self.official_qq)
            except Exception as e:
                return {"ok": False,
                        "reason": f"候选群查询失败: {type(e).__name__}: {e}"}
            if not candidates:
                return {"ok": False,
                        "reason": "同机机器人里没有「官方机器人所在」的群"
                                  "（这个群可能没有其他在线 NapCat 机器人）"}
            if len(candidates) == 1:
                return self._bind(bind, candidates[0], "候选唯一")
        else:
            candidates = None          # 不知道官方 QQ 号：不缩候选，直接搜全部群

        # ② 被动：用触发消息的内容对号（零打扰）
        text = (trigger_text or "").strip()
        if len(text) >= self.min_len:
            matches = self._search(text, candidates, now)
            if len(matches) == 1:
                return self._bind(bind, matches[0], "内容匹配")
            if len(matches) > 1:
                self._log(f"[自动绑定] 内容同时命中 {len(matches)} 个群，改用校验码")

        # ③ 主动：一次性校验码（群里会看到一行，绑完撤回）
        code = secrets.token_hex(3).upper()
        try:
            token_msg_id = send_token(self.token_text(code)) or ""
        except Exception as e:
            return {"ok": False, "reason": f"发送校验消息失败: {type(e).__name__}: {e}"}
        self._log(f"[自动绑定] 已发送校验消息（{code}），等待其他机器人看到…")

        deadline = time.time() + self.poll_timeout
        while time.time() < deadline:
            time.sleep(self.poll_interval)
            matches = self._search(code, candidates, time.time())
            if len(matches) == 1:
                res = self._bind(bind, matches[0], "校验码")
                if token_msg_id and recall:
                    try:
                        recall(token_msg_id)
                        self._log("[自动绑定] 已撤回校验消息")
                    except Exception as e:
                        self._log(f"[自动绑定] 撤回校验消息失败: {type(e).__name__}: {e}")
                return res
            if len(matches) > 1:
                self._log(f"[自动绑定] 校验码同时出现在 {len(matches)} 个群，放弃本轮")
                break
        return {"ok": False,
                "reason": f"校验码在 {self.poll_timeout}s 内没被其他机器人看到"
                          f"（群里可能没有在线的 NapCat 机器人）"}

    # ---------------- 发言人识别（openid → QQ 号）----------------
    def identify_user(self, group_id, text, *, nick="", card="", now=None):
        """用「他刚说的这句话」在 QQ 群里认出发言人的 QQ 号。

        严格匹配，认不出来就不绑：
          · 内容 ≥ min_len 字，且 QQ 群历史里有同一条（包含匹配 + user_window_sec 时间窗）；
          · 如果两边都有昵称/群名片，必须至少有一个相同；
          · 命中的 QQ 号必须唯一（同一人多条消息不算歧义）。
        """
        text = (text or "").strip()
        if len(text) < self.min_len:
            return {"ok": False, "reason": "内容太短，不用于识别发言人"}
        now = time.time() if now is None else now
        try:
            msgs = self.probe.find_message(group_id, text,
                                           within_sec=self.user_window_sec, now=now)
        except Exception as e:
            return {"ok": False, "reason": f"查群消息失败: {type(e).__name__}: {e}"}
        if not msgs:
            return {"ok": False, "reason": "QQ 群里没找到这句（可能不在同一群/机器人没在线）"}

        want = {(n or "").strip() for n in (nick, card) if (n or "").strip()}
        if want:
            # 探针给的是"群名片，没有就 QQ 昵称"，官方事件两个都有 → 任一相同即认为同一个人
            msgs = [m for m in msgs if (m.get("nick") or "").strip() in want]
            if not msgs:
                return {"ok": False, "reason": "QQ 群里的同名消息昵称/群名片对不上"}

        uids = {m.get("user_id") for m in msgs if m.get("user_id")}
        if len(uids) != 1:
            return {"ok": False, "reason": f"这句话命中 {len(uids)} 个不同 QQ 号，无法确定"}
        return {"ok": True, "qq": str(uids.pop())}

    # ---------------- 内部 ----------------
    def _search(self, text, candidates, now):
        try:
            return self.probe.find_text(text, candidates=candidates,
                                        within_sec=self.window_sec, now=now)
        except Exception as e:
            self._log(f"[自动绑定] 群消息查询失败: {type(e).__name__}: {e}")
            return []

    def _bind(self, bind, match, method):
        gid = str(match.get("group_id") or "")
        name = str(match.get("name") or "")
        if not gid:
            return {"ok": False, "reason": "匹配到的群号为空"}
        try:
            ok, msg = bind(gid, name)
        except Exception as e:
            return {"ok": False, "reason": f"写入绑定失败: {type(e).__name__}: {e}"}
        if not ok:
            return {"ok": False, "reason": msg or "绑定失败"}
        return {"ok": True, "group_id": gid, "name": name, "method": method,
                "inst_name": match.get("inst_name") or ""}
