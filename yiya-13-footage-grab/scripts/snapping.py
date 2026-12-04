#!/usr/bin/env python3
"""起止扩到整句（grab.py 用）：字幕句号 → 本机识别句号 → 停顿 → 字幕条边界，**每一头各自记下实际用了哪种**。
苹果识别几乎不给句号（2026-12-03 评测：三次都落空），所以停顿是主力兜底；报告和登记表只写实际发生的，不写打算做的。
⚪ 句号吸附的机制参考 Subcast highlights.rs snap_clip_bounds（AGPL，只借思路，代码自写）。"""
import json

END_PUNCT = tuple("。！？!?.…」”\"")
# 识别会在「就是」「然后」后面错打句号（2026-12-03 评测 g1：成品停在「…对我自己来讲就是。」）：以这些词收尾的不算说完
DANGLING = ("就是", "然后", "所以", "因为", "但是", "那个", "这个", "而且", "或者", "比如", "其实", "如果", "的话", "就", "的", "跟", "和")


def _ends(c):
    return c["t"].rstrip().endswith(END_PUNCT)


def snap_to_cues(cues, s, e, max_extend=15.0):
    """起止扩到整句。有标点：起点往前补（前一条没收句、间隔 <0.6 秒，最多 2 条），终点往后补到句号（最多 3 条）。
    字幕几乎没有标点（自动字幕常见）：只扩到所在字幕条的边界。返回 (起, 止, 说明)。"""
    if not cues:
        return s, e, "没有字幕，未按句扩"
    punct = sum(_ends(c) for c in cues) / len(cues) >= 0.2
    i = next((k for k, c in enumerate(cues) if c["s"] <= s < c["e"]), None)
    if i is None:
        i = next((k for k, c in enumerate(cues) if c["s"] >= s), len(cues) - 1)
    j = next((k for k, c in enumerate(cues) if c["s"] < e <= c["e"]), None)
    if j is None:
        j = max([k for k, c in enumerate(cues) if c["e"] <= e] or [i])
    j = max(i, j)
    if punct:
        steps = 0
        while i > 0 and steps < 2 and not _ends(cues[i - 1]) and cues[i]["s"] - cues[i - 1]["e"] < 0.6 \
                and s - cues[i - 1]["s"] <= max_extend:
            i, steps = i - 1, steps + 1
        steps = 0
        while not _ends(cues[j]) and j + 1 < len(cues) and steps < 3 and cues[j + 1]["s"] - cues[j]["e"] < 0.6 \
                and cues[j + 1]["e"] - e <= max_extend:
            j, steps = j + 1, steps + 1
        how = "按字幕句号扩到整句"
    else:
        how = "字幕没有标点，扩到字幕条边界"
    s2 = max(cues[i - 1]["e"] if i > 0 else 0.0, cues[i]["s"] - 0.15)
    e2 = min(cues[j + 1]["s"] if j + 1 < len(cues) else cues[j]["e"] + 0.25, cues[j]["e"] + 0.25)
    return round(max(0.0, s2), 3), round(e2, 3), how


def silence_ends(sil, s, e, window=6.0):
    """每一头单独找停顿：起点往前找最近一段停顿的结尾，终点往后找最近一段停顿的开头（window 秒内）。
    返回 (新起点或 None, 新终点或 None)；None＝这一头附近没有停顿。"""
    starts = [se for ss, se in sil if s - window <= se <= s + 0.3]
    ends = [ss for ss, se in sil if e - 0.3 <= ss <= e + window]
    s2 = round(max(0.0, max(starts) - 0.1), 3) if starts else None
    e2 = round(min(ends) + 0.15, 3) if ends else None
    return s2, e2


def snap_to_silence(sil, s, e, window=6.0):
    """两头都按停顿扩，找不到的那头不动。返回 (起, 止, 说明)。"""
    s2, e2 = silence_ends(sil, s, e, window)
    how = "按停顿扩到整句" if (s2 is not None or e2 is not None) else "附近没找到停顿，按原时间"
    return (s if s2 is None else s2), (e if e2 is None else e2), how


def has_punct(cues):
    return sum(_ends(c) for c in cues) / max(1, len(cues)) >= 0.2


def words_to_sentences(lines, off=0.0):
    """苹果识别 --split-words 的逐字 JSON 行（毫秒）→ 以句号/问号/叹号收尾的句子。"""
    out, cur = [], []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            w = json.loads(ln)
        except ValueError:
            continue
        t = str(w.get("text", "")).strip()
        if not t:
            continue
        if t.strip("。？！?!.…") == "" and cur:  # 单独的标点：收句
            cur[-1]["t"] += t
        else:
            cur.append({"s": w["start"] / 1000 + off, "e": w["end"] / 1000 + off, "t": t})
        if cur and cur[-1]["t"].endswith(("。", "？", "！", "?", "!")):
            out.append({"s": cur[0]["s"], "e": cur[-1]["e"], "t": "".join(x["t"] for x in cur)})
            cur = []
    if cur:
        out.append({"s": cur[0]["s"], "e": cur[-1]["e"], "t": "".join(x["t"] for x in cur)})
    return out


def dangling(t):
    """句子是不是停在连接词上（识别错打句号）。"""
    core = t.rstrip("".join(END_PUNCT) + "，,、 ")
    return core.endswith(DANGLING)


# 下一句以这些承接词开头，说明前面那个句号是识别按换气停顿错打的，话还没说完（列举、递进、顺接）
CONTINUERS = ("然后", "还有", "以及", "而且", "并且", "包括", "接着", "再加上")


def continues(t):
    """这一句是不是接着上一句说的（以承接词开头）。"""
    return t.lstrip("，,、 ").startswith(CONTINUERS)


def trusted_end(sents, e, sil, gap=0.5):
    """识别给的句尾可不可信，三条都满足才算：
    1. 句子不以连接词收尾（dangling）；
    2. 下一句不以承接词开头（continues）；
    3. 句尾落在一段停顿里或紧挨着停顿：存在停顿 (ss, se) 满足 ss ≤ 句尾＋gap 且 se ≥ 句尾－0.1。
       苹果识别的字结束时间常常伸进后面的停顿里：2026-12-04 g2 窗口 8 个真句尾，停顿开始比字结束早 0.13–0.47 秒，
       旧规则「停顿开始 ≥ 句尾－0.3」把其中 5 个真句尾判成不可信。"""
    if not sents:
        return False
    order = sorted(sents, key=lambda x: x["e"])
    k = min(range(len(order)), key=lambda i: abs(order[i]["e"] - e))
    sent = order[k]
    if dangling(sent["t"]):
        return False
    if k + 1 < len(order) and continues(order[k + 1]["t"]):
        return False
    return any(ss <= sent["e"] + gap and se >= sent["e"] - 0.1 for ss, se in sil)


def next_trusted_end(sents, e, sil, hi):
    """从 e 往后找第一个可信句尾（不停在连接词上、后面有停顿、在取样窗口内）；找不到返回 None。"""
    for x in sorted(sents, key=lambda y: y["e"]):
        if x["e"] >= e - 0.05 and x["e"] + 0.2 <= hi and _ends(x) and trusted_end(sents, x["e"], sil):
            return round(x["e"] + 0.15, 3)
    return None


def snap_in_window(sents, a, b, lo, hi):
    """在取样窗口 [lo, hi] 里按识别出的句子扩。窗口边上被截断的半句不能当句首/句尾：那一头保持原时间并说明。"""
    s2, e2, _ = snap_to_cues(sents, a, b)
    notes, first, last = [], sents[0], sents[-1]
    if lo > 0 and s2 <= first["s"] and first["s"] <= lo + 0.5:
        s2 = a
        notes.append("开头那句太长、超出取样窗口，起点没动")
    if not last["t"].endswith(END_PUNCT) and e2 > last["s"]:
        e2 = b
        notes.append("结尾那句太长、超出取样窗口，终点没动")
    return s2, e2, "按本机识别的句号扩到整句" + ("；" + "；".join(notes) if notes else "")


def combine_ends(a, b, asr=None, sil=(), cues=()):
    """每一头按「识别句号 → 停顿 → 字幕条边界 → 不动」依次兜底，说明里分开写起点、终点各用了哪种。
    asr：(起, 止, 说明) 或 None（没跑识别或识别没给句号）。返回 (起, 止, 说明)。"""
    res = []
    ss, se = silence_ends(list(sil), a, b)
    cs, ce, chow = snap_to_cues(list(cues), a, b) if cues else (None, None, "")
    for k, (orig, sil_v, cue_v, tag) in enumerate(((a, ss, cs, "起点"), (b, se, ce, "终点"))):
        if asr and tag == "终点" and "终点不可信" in asr[2] and sil_v is not None:
            res.append((sil_v, "终点按停顿（识别的句号停在连接词上或后面没有停顿，不可信）"))
        elif asr and tag + "没动" not in asr[2] and not (tag == "终点" and "终点不可信" in asr[2]):
            res.append((asr[k], f"{tag}按识别句号" + ("（原句尾停在连接词上或后面没停顿，顺延到下一个完整句尾）"
                                                    if tag == "终点" and "顺延" in asr[2] else "")))
        elif sil_v is not None:
            res.append((sil_v, f"{tag}按停顿（识别没给句号）"))
        elif cue_v is not None:
            res.append((cue_v, f"{tag}按字幕条边界（没句号也没停顿）"))
        else:
            res.append((orig, f"{tag}没找到句界、按原时间，请学员听这一头"))
    return res[0][0], res[1][0], "；".join(x[1] for x in res)
