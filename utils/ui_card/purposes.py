# -*- coding: utf-8 -*-
"""UI 卡片用途（purpose）的数据契约与校验。

每个 purpose 一份固定 schema：插件/业务方只传 dict，主程序用 validate() 验完再
交给模板 draw()。字段定义来自 docs/UI_CARD_TEMPLATE_SPEC.md（status/list）和
docs/UI_CARD_PURPOSE_REQUIREMENTS.md（P1 的 content/profile/ranking/notice）。

约定：
- 未知字段忽略；必填缺失 / 类型错 / 枚举越界 / 数量越界 → ValueError，路径精确到
  字段（如 ``entries[2].rank``）。
- 可选文本默认 ""、数组默认 []、布尔默认 False（校验不修改输入，模板用 .get）。
- 只有显式标注可空的字段接受 None（avatar/cover/author 等 ImageSource 的 None）。
- bool 不是 int：value/rank 之类整数不接受 True/False。
"""
from __future__ import annotations

import math

TAG_KINDS = {"success", "info", "muted", "warn", "accent"}
STATES = {"on", "off", "unknown"}
ROW_KINDS = {"on", "off", "mode"}
TONES = {"accent", "success", "warn", "danger", "neutral"}
NOTICE_TONES = {"info", "success", "warn", "error"}

# 公开给 UI 的用途顺序（也是 list_purposes() 的返回顺序）
PURPOSES = {
    "status": {"label": "状态卡", "priority": "P0"},
    "list": {"label": "列表卡", "priority": "P0"},
    "content": {"label": "内容 / 媒体预览", "priority": "P1"},
    "profile": {"label": "人物 / 资料", "priority": "P1"},
    "ranking": {"label": "排行榜", "priority": "P1"},
    "notice": {"label": "告警 / 通知", "priority": "P1"},
}


def _fail(path: str, msg: str):
    raise ValueError(f"{path}: {msg}")


def _dict(v, path):
    if not isinstance(v, dict):
        _fail(path, "必须是 JSON 对象")
    return v


def _list(v, path):
    if not isinstance(v, list):
        _fail(path, "必须是数组")
    return v


def _req_str(d, key, path, nonempty=True):
    if key not in d:
        _fail(path, "缺少必填字段")
    v = d[key]
    if not isinstance(v, str):
        _fail(path, "必须是字符串")
    if nonempty and not v.strip():
        _fail(path, "不能为空")
    return v


def _opt_str(d, key, path):
    if key not in d:
        return
    v = d[key]
    if not isinstance(v, str):
        _fail(path, "必须是字符串")
    return v


def _opt_bool(d, key, path):
    if key not in d:
        return
    if not isinstance(d[key], bool):
        _fail(path, "必须是布尔值")
    return d[key]


def _req_bool(d, key, path):
    if key not in d:
        _fail(path, "缺少必填字段")
    if not isinstance(d[key], bool):
        _fail(path, "必须是布尔值")
    return d[key]


def _req_list(d, key, path):
    if key not in d:
        _fail(path, "缺少必填字段")
    return _list(d[key], path)


def _value_ok(v):
    """展示数值：非空字符串 / 有限 int/float（bool 不算）/ 0 合法。"""
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return math.isfinite(v)
    if isinstance(v, str):
        return bool(v.strip())
    return False


def _req_value(d, key, path):
    if key not in d:
        _fail(path, "缺少必填字段")
    if not _value_ok(d[key]):
        _fail(path, "必须是非空字符串或有限数字（不能是布尔值）")


def _opt_enum(d, key, path, allowed):
    if key not in d:
        return
    v = d[key]
    if not isinstance(v, str) or v not in allowed:
        _fail(path, f"必须是 {'|'.join(sorted(allowed))} 之一")


def _opt_image(d, key, path, *, nullable=True):
    """ImageSource: 本地绝对路径 str / bytes / (nullable) None。不检查文件存在。"""
    if key not in d:
        return
    v = d[key]
    if v is None:
        if nullable:
            return
        _fail(path, "不能为 null")
    if isinstance(v, str):
        if not v.strip():
            _fail(path, "路径字符串不能为空")
        return
    if isinstance(v, (bytes, bytearray)):
        return
    _fail(path, "必须是本地路径字符串、bytes 或 null")


def _req_image(d, key, path):
    if key not in d:
        _fail(path, "缺少必填字段")
    v = d[key]
    if isinstance(v, str) and v.strip():
        return
    if isinstance(v, (bytes, bytearray)):
        return
    _fail(path, "必须是本地路径字符串或 bytes")


def _tag(v, path):
    _dict(v, path)
    _req_str(v, "text", path + ".text")
    _opt_enum(v, "kind", path + ".kind", TAG_KINDS)


def _tags(d, key, path, *, max_count):
    if key not in d:
        return
    arr = _list(d[key], path)
    if len(arr) > max_count:
        _fail(path, f"最多 {max_count} 个")
    for i, item in enumerate(arr):
        _tag(item, f"{path}[{i}]")


def validate_status(d):
    d = _dict(d, "data")
    _req_str(d, "title", "title")
    _opt_str(d, "subtitle", "subtitle")
    _opt_image(d, "avatar", "avatar")
    _opt_str(d, "warn", "warn")
    _opt_str(d, "footer", "footer")

    rows = []
    if "rows" in d:
        rows = _list(d["rows"], "rows")
        for i, row in enumerate(rows):
            p = f"rows[{i}]"
            _dict(row, p)
            _req_str(row, "name", p + ".name")
            _req_bool(row, "on", p + ".on")
            _opt_enum(row, "kind", p + ".kind", ROW_KINDS)
            _opt_bool(row, "indent", p + ".indent")
            _opt_str(row, "label", p + ".label")
            _opt_str(row, "command", p + ".command")

    sections = []
    if "sections" in d:
        sections = _list(d["sections"], "sections")
        for i, sec in enumerate(sections):
            p = f"sections[{i}]"
            _dict(sec, p)
            _req_str(sec, "name", p + ".name")
            _opt_str(sec, "sub", p + ".sub")
            if "overall" not in sec:
                _fail(p + ".overall", "缺少必填字段")
            _opt_enum(sec, "overall", p + ".overall", STATES)
            _opt_str(sec, "state_label", p + ".state_label")
            _opt_str(sec, "note", p + ".note")
            if "chips" in sec:
                chips = _list(sec["chips"], p + ".chips")
                for j, chip in enumerate(chips):
                    cp = f"{p}.chips[{j}]"
                    _dict(chip, cp)
                    _req_str(chip, "label", cp + ".label")
                    if "state" not in chip:
                        _fail(cp + ".state", "缺少必填字段")
                    _opt_enum(chip, "state", cp + ".state", STATES)

    if not rows and not sections:
        _fail("rows/sections", "至少需要一条 rows 或 sections")


def validate_list(d):
    d = _dict(d, "data")
    _req_str(d, "title", "title")
    _opt_str(d, "subtitle", "subtitle")
    items = _req_list(d, "items", "items")
    if not items:
        _fail("items", "至少需要 1 条")
    for i, item in enumerate(items):
        p = f"items[{i}]"
        _dict(item, p)
        _req_str(item, "title", p + ".title")
        _opt_str(item, "subtitle", p + ".subtitle")
        _opt_bool(item, "muted", p + ".muted")
        _tags(item, "tags", p + ".tags", max_count=4)
    _opt_str(d, "footer", "footer")


def validate_content(d):
    d = _dict(d, "data")
    _req_str(d, "title", "title")
    _opt_str(d, "subtitle", "subtitle")
    if "author" in d and d["author"] is not None:
        a = _dict(d["author"], "author")
        _req_str(a, "name", "author.name")
        _opt_str(a, "subtitle", "author.subtitle")
        _opt_image(a, "avatar", "author.avatar")
    elif "author" in d and d["author"] is None:
        pass
    _opt_image(d, "cover", "cover")
    _opt_str(d, "cover_badge", "cover_badge")
    _tags(d, "tags", "tags", max_count=6)
    _opt_str(d, "body", "body")
    if "images" in d:
        imgs = _list(d["images"], "images")
        if len(imgs) > 6:
            _fail("images", "最多 6 张")
        for i, img in enumerate(imgs):
            if img is None:
                continue
            _req_image({"v": img}, "v", f"images[{i}]")
    _opt_str(d, "footer", "footer")


def validate_profile(d):
    d = _dict(d, "data")
    _req_str(d, "title", "title")
    _opt_str(d, "subtitle", "subtitle")
    _opt_image(d, "avatar", "avatar")
    _tags(d, "badges", "badges", max_count=6)

    if "metrics" in d:
        metrics = _list(d["metrics"], "metrics")
        if len(metrics) > 4:
            _fail("metrics", "最多 4 个")
        for i, m in enumerate(metrics):
            p = f"metrics[{i}]"
            _dict(m, p)
            _req_str(m, "label", p + ".label")
            _req_value(m, "value", p + ".value")
            _opt_str(m, "unit", p + ".unit")
            _opt_enum(m, "tone", p + ".tone", TONES)

    if "fields" in d:
        fields = _list(d["fields"], "fields")
        if len(fields) > 8:
            _fail("fields", "最多 8 条")
        for i, f in enumerate(fields):
            p = f"fields[{i}]"
            _dict(f, p)
            _req_str(f, "label", p + ".label")
            _req_value(f, "value", p + ".value")
    _opt_str(d, "footer", "footer")


def validate_ranking(d):
    d = _dict(d, "data")
    _req_str(d, "title", "title")
    _opt_str(d, "subtitle", "subtitle")
    entries = _req_list(d, "entries", "entries")
    if not 1 <= len(entries) <= 30:
        _fail("entries", "数量必须在 1–30 之间")
    for i, e in enumerate(entries):
        p = f"entries[{i}]"
        _dict(e, p)
        if "rank" not in e:
            _fail(p + ".rank", "缺少必填字段")
        rank = e["rank"]
        if isinstance(rank, bool) or not isinstance(rank, int) or rank <= 0:
            _fail(p + ".rank", "必须是正整数")
        _req_str(e, "name", p + ".name")
        _opt_str(e, "subtitle", p + ".subtitle")
        _opt_image(e, "avatar", p + ".avatar")
        _req_value(e, "value", p + ".value")
        _opt_str(e, "unit", p + ".unit")
        _opt_bool(e, "highlight", p + ".highlight")
    _opt_str(d, "footer", "footer")


def validate_notice(d):
    d = _dict(d, "data")
    if "tone" not in d:
        _fail("tone", "缺少必填字段")
    _opt_enum(d, "tone", "tone", NOTICE_TONES)
    _req_str(d, "title", "title")
    _opt_str(d, "subtitle", "subtitle")
    _opt_str(d, "body", "body")
    _opt_str(d, "footer", "footer")
    if "items" in d:
        items = _list(d["items"], "items")
        if len(items) > 12:
            _fail("items", "最多 12 项")
        for i, s in enumerate(items):
            if not isinstance(s, str) or not s.strip():
                _fail(f"items[{i}]", "必须是非空字符串")


_VALIDATORS = {
    "status": validate_status,
    "list": validate_list,
    "content": validate_content,
    "profile": validate_profile,
    "ranking": validate_ranking,
    "notice": validate_notice,
}


def validate(purpose: str, data) -> None:
    """校验一份用途数据；失败抛 ValueError（带字段路径）。成功返回 None。"""
    if purpose not in _VALIDATORS:
        raise ValueError(f"未知 purpose: {purpose!r}（可用: {', '.join(PURPOSES)}）")
    _VALIDATORS[purpose](data)
