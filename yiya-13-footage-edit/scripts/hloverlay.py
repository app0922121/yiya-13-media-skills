#!/usr/bin/env python3
"""成片上的字（yiya-13-footage-edit 路线 A）：顶部标题、名字条、金句、底部出处，以及 H12。只用 Python 标准库＋osascript 画透明 PNG。

名字条为什么跟着人走（2026-12-04 第三轮盲评）：旧版标题下面一直挂「小林 · 某公司创始人」，主持人说话的十几秒里观众会以为他就是 小林。
现在的规则（选最不容易认错人的做法）：
  - 只在「画面上的人＝正在说话的人」时，在画面正下方显示这个人的名字，每次开口最多 4 秒；
  - 画面上是谁认不出（hlspeaker.tag_people 没认出）、或画面上是在听的人（原片的反应镜头）时不显示——
    名字条贴在画面下面，观众一定把它当成画面里这个人；不确定就不挂，宁可少不可错；
  - 嘉宾在左还是右：picks.json 的 guest_side 优先；没写就按说话时长推断（嘉宾说得多，≥1.5 倍才认），报告里写明请核；
  - 主持人的名字只用 picks.json 的 host（从 source_info.md 的频道名或逐字稿找），没有就不显示，不编。
出处（节目名）和嘉宾身份分开：出处固定在底部一行小字「出处：…」，不贴在任何人的脸下面。
"""
import difflib
import os
import re

import hlcaps
import reframe

TITLE_MAX = 16      # 顶部标题 ≤16 字（英文字母算半个）
TITLE_SIZE, TAG_SIZE, QUOTE_SIZE, CREDIT_SIZE = 80, 38, 46, 30
TAG_MAX, TAG_MIN = 4.0, 0.8   # 名字条每次开口最多 4 秒；不到 0.8 秒的不挂
TALK_RATIO = 1.5              # 推断嘉宾在哪边：说话时长要多 1.5 倍以上
REACT_MIN = 2.0               # 反应镜头 ≥2 秒才列进 H13（更短的插一下是正常剪法；名字条照样不挂）


def title_lines(title):
    """标题断成 1–2 行：有「｜」、空格、逗号就在那儿断；太长在不拆词、最靠中间的地方断。"""
    t = title.strip()
    for sep in ("｜", "|", "，", "：", " "):
        if sep in t and hlcaps.width(t) > 9:
            a, b = t.split(sep, 1)
            return [a.strip(), b.strip()]
    if hlcaps.width(t) <= 10:
        return [t]
    toks = hlcaps.tokens([t])[0] if t else []
    best = min((p for p in range(2, len(t) - 1) if not hlcaps.inside_word(t, p, toks)),
               key=lambda p: abs(hlcaps.width(t[:p]) - hlcaps.width(t) / 2), default=len(t) // 2)
    return [t[:best], t[best:]]


def enabled(meta, clip):
    return bool(meta.get("overlay", True) and clip.get("overlay", True))


def texts(meta, clip):
    """这一条的标题、嘉宾、主持人、出处、金句（单条覆盖顶层）。"""
    g = (lambda k, mk=None: (clip.get(k) or meta.get(mk or k) or "").strip())
    return {"title": g("title"), "who": g("who"), "host": g("host"), "source": (clip.get("source") or meta.get("credit") or "").strip(),
            "quote": g("quote")}


def title_band(meta, clip, W, H, tmp):
    """顶部标题。返回 ([(png, x, y)], 标题带下沿 px)。抖音顶部 ~9% 是「关注／推荐」栏：一行从 10.5% 起，两行从 7% 起。"""
    t = texts(meta, clip)["title"]
    if not (enabled(meta, clip) and t):
        return [], 0
    tls = title_lines(t)
    y = int(H * ((0.105 if len(tls) < 2 else 0.07) if H > W * 1.5 else 0.05))
    items, pos = [], []
    for k, ln in enumerate(tls):
        p = os.path.join(tmp, f"title{k}.png")
        items.append({"text": ln, "out": p, "size": TITLE_SIZE, "color": [1, 0.86, 0.25], "stroke": -6.0, "box": 0})
        pos.append((p, 0, y))
        y += int(TITLE_SIZE * 1.3)
    reframe.draw_texts(items, W, int(TITLE_SIZE * 1.3))
    return pos, y + 8


def people(meta, clip, talk):
    """{0 左 / 1 右: 名字}，以及怎么定的。talk = {0: 左边说话秒数, 1: 右边}（按声音判断，所有片段合计）。"""
    t = texts(meta, clip)
    gs = (clip.get("guest_side") or meta.get("guest_side") or "").strip().lower()
    if gs in ("left", "right", "左", "右"):
        g, how = (0 if gs in ("left", "左") else 1), f"picks.json 指定嘉宾在{'左' if gs in ('left', '左') else '右'}边"
    elif talk and max(talk.values()) > 0 and max(talk.values()) >= TALK_RATIO * min(talk.values()):
        g = max(talk, key=talk.get)
        how = f"按说话时长推断嘉宾在{'左右'[g]}边（{talk[g]:.0f} 秒 vs {talk[1 - g]:.0f} 秒，请核；picks.json 写 guest_side 可指定）"
    else:
        return {}, "两边说话时长差不多，认不出哪位是嘉宾（picks.json 写 guest_side: left/right）"
    lab = {g: t["who"], 1 - g: t["host"]}
    return {k: v for k, v in lab.items() if v}, how


def _merge(spans, gap=0.4):
    out = []
    for s, e, w in sorted(spans):
        if out and out[-1][2] == w and s - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e, w])
    return out


def tag_spans(shown, voice, labels):
    """shown: [(成片起, 止, 画面上是谁 0/1/None)]；voice: [(成片起, 止, 谁在说 0/1)]。
    返回 (名字条 [(起, 止, 名字)], 反应镜头 [(起, 止)]＝画面上的人在听、另一位在说)。"""
    both, react = [], []
    for us, ue, who in shown:
        for vs, ve, v in voice:
            s, e = max(us, vs), min(ue, ve)
            if e - s > 0.05 and who is not None:
                (both if v == who else react).append([s, e, who])
    tags = [(round(s, 2), round(min(e, s + TAG_MAX), 2), labels[w]) for s, e, w in _merge(both)
            if w in labels and e - s >= TAG_MIN]
    return tags, [(round(s, 2), round(e, 2)) for s, e, _ in _merge(react) if e - s >= REACT_MIN]


def lower(meta, clip, W, H, tmp, fgb, capsize, cap_y_def, cap_max, labels):
    """画面下面那一块（从上到下）：名字条一行 → 字幕 → 金句 → 底部出处（贴在平台文案区上沿）。
    fgb：前景画面下沿（px，None＝铺满裁切）。返回 {"cap_y", "tags": {名字: (png, y)}, "items": [(png, x, y)], "quote", "credit"}。"""
    t = texts(meta, clip)
    on = enabled(meta, clip)
    tag_h = int(TAG_SIZE * 2.0)
    has_tag = on and bool(labels)
    if fgb is None:
        cap_c = H * cap_y_def
        tag_y = int(cap_c - capsize * 1.1 - tag_h)
    else:
        tag_y = int(fgb + 6)
        cap_c = min(fgb + 6 + (tag_h if has_tag else 0) + capsize * 0.95, H * cap_max)
    cap_y = int(cap_c - capsize * 1.1)
    out = {"cap_y": cap_y, "tags": {}, "items": [], "quote": None, "credit": None}
    if not on:
        return out
    draw, y = [], cap_y + int(capsize * 2.2)
    for name in sorted(set(labels.values())) if has_tag else []:
        p = os.path.join(tmp, f"tag{len(out['tags'])}.png")
        draw.append(({"text": name, "out": p, "size": TAG_SIZE, "color": [1, 1, 1], "stroke": 0, "box": 0.55}, tag_h))
        out["tags"][name] = (p, tag_y)
    if t["quote"]:
        p = os.path.join(tmp, "quote.png")
        qh = int(QUOTE_SIZE * 2.0)
        draw.append(({"text": t["quote"], "out": p, "size": QUOTE_SIZE, "color": [1, 0.86, 0.25], "stroke": 0, "box": 0.6}, qh))
        out["items"].append((p, 0, y + 6))
        out["quote"] = t["quote"]
        y += 6 + qh
    if t["source"]:
        p = os.path.join(tmp, "credit.png")
        chh = int(CREDIT_SIZE * 1.8)
        draw.append(({"text": "出处：" + t["source"], "out": p, "size": CREDIT_SIZE, "color": [0.78, 0.78, 0.78], "stroke": 0, "box": 0}, chh))
        out["items"].append((p, 0, max(y + 10, int(H * cap_max) - chh)))
        out["credit"] = t["source"]
    for it, h in draw:
        reframe.draw_texts([it], W, h)
    return out


def tag_enable(spans, name):
    """ffmpeg overlay 的 enable 表达式：这个名字的所有显示区间。"""
    return "+".join(f"between(t\\,{s:.2f}\\,{e:.2f})" for s, e, n in spans if n == name)


def is_original(quote, text):
    """金句是不是原话：去掉标点后，按顺序能在原话里找到 ≥85% 的字。"""
    q = re.sub(r"[^\w]", "", quote)
    m = difflib.SequenceMatcher(None, q, re.sub(r"[^\w]", "", text), autojunk=False)
    return bool(q) and sum(b.size for b in m.get_matching_blocks()) >= 0.85 * len(q)


def h12(meta, clip, low, title, tags, how, react, text):
    """H12 标题和角标：标题 ≤16 字；名字条跟着画面上正在说话的人（怎么认的写明）；出处；金句是原话。"""
    if not enabled(meta, clip):
        return None
    t = texts(meta, clip)
    if not (title or t["who"] or t["source"]):
        return "❌", "开了标题角标但标题、嘉宾、出处都没写"
    bad, warn, say = [], [], [f"标题「{title}」" if title else "没写标题"]
    if hlcaps.width(title) > TITLE_MAX:
        bad.append(f"标题超过 {TITLE_MAX} 字")
    if tags:
        names = sorted({n for _, _, n in tags})
        say.append(f"名字条 {len(tags)} 次（{'、'.join(names)}；只在画面上的人正在说话时显示，每次 ≤{TAG_MAX:.0f} 秒；{how}）")
        if "推断" in (how or ""):
            warn.append("嘉宾在哪边是推断的")
    else:
        say.append(f"没挂名字条（{how or '画面上是谁认不出'}）")
        if t["who"]:
            warn.append("有嘉宾身份但没挂上")
    if not t["host"]:
        say.append("主持人名字没写（picks.json 的 host），主持人说话时不挂名字")
    if react:
        say.append("原片反应镜头（画面是在听的人）不挂名字")
    say.append(f"出处「{low.get('credit')}」在底部" if low.get("credit") else "没写出处")
    if not low.get("credit"):
        warn.append("缺出处")
    if low.get("quote"):
        q = low["quote"]
        nums = set(re.findall(r"\d+", q)) - set(re.findall(r"\d+", text))
        ok = is_original(q, text)
        say.append(f"金句「{q}」" + ("是原话" if ok else "不是原话（请改成原话或删掉）") + (f"，数字 {sorted(nums)} 原话里没有" if nums else ""))
        if nums:
            bad.append("金句数字原话里没有")
        elif not ok:
            warn.append("金句不是原话")
    if not title:
        warn.append("缺标题")
    st = "❌" if bad else ("⚠" if warn else "✅")
    return st, "；".join(say + ([f"问题：{'、'.join(bad + warn)}"] if bad or warn else []))
