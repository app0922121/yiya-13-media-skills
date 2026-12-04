#!/usr/bin/env python3
"""谁在说话（yiya-13-footage-edit 路线 A，分屏双人取景用）。只用 Python 标准库＋ffmpeg。

为什么要它：只看嘴部帧差判说话人不稳——主持人听的时候点头、笑、嘴对着话筒，帧差也高；
加上原来「领先 15% 且停满 1.5 秒才换人」是边走边判（因果），镜头刚切进来、片头片尾就会对着不说话的那位（2026-12-04 盲评：
Y3 开头 0.5 秒、Y1 结尾 1.5 秒、Y2 结尾 3 秒都对错了人）。
做法：
  1. 声音：逐字取中间 40 毫秒算音高（自相关），整段分成高低两类（两人音高差 ≥4 个半音才算分得开），前后 5 个字多数票去掉倍频错。
  2. 声音类别 ↔ 左右两张脸：在分屏镜头里，看每一类说话时哪张脸的嘴部帧差占比高（整段累计，不靠单个时刻）。
  3. 分不开（两人音高接近）或对不上时，退回嘴部帧差，但用前后都看的 Viterbi 分段（不是边走边判），不会滞后。
  4. 换人的时刻放在新说话人第一个字前 0.1 秒（不早于上一位最后一个字结束）；短于 0.7 秒的插话（「对」「嗯」）不切。
H13 用同一份声音判断，量「说话人换了以后画面多久才跟上」「画面对着不说话的人共几秒」。
单人镜头里是谁（2026-12-04 第三轮盲评：身份条一直写嘉宾，主持人说话时也写；原片的反应镜头被当成「给错人」）：
  单人镜头的整幅画面和分屏左右两格比颜色直方图（各自房间的背景差得很远：书架 vs 窗户，实测相似度 0.86 vs 0.18），
  差距够大才认，认不出就当「不知道是谁」——名字条不显示，不猜。
"""
import array
import math
import subprocess

SR = 8000
F0_LO, F0_HI = 70, 400
SEP_MIN = 4.0         # 两类音高中心至少差 4 个半音，才算两个人分得开
SHORT_RUN = 0.7       # 短于 0.7 秒的插话不切画面
LEAD_IN = 0.10        # 新说话人第一个字前 0.1 秒切过去
SWITCH_COST = 1.5     # 嘴部帧差退路：Viterbi 换人代价（约等于 0.75 秒「明显领先」的证据）


def _pcm(src, a, b):
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", src, "-vn",
                        "-ac", "1", "-ar", str(SR), "-af", "highpass=f=60,lowpass=f=1000", "-f", "s16le", "-"], capture_output=True)
    x = array.array("h")
    x.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
    return x


def f0_at(x, i, n=320):
    """第 i 个采样起 n 个采样的音高（Hz）；不像浊音（自相关 <0.55）或太轻返回 None。"""
    lo, hi = SR // F0_HI, SR // F0_LO
    if i < 0 or i + n + hi > len(x):
        return None
    seg = x[i:i + n + hi]
    head = seg[:n]
    e0 = sum(v * v for v in head)
    if e0 < 1e6:
        return None
    rs = {}
    for lag in range(lo, hi + 1):
        tail = seg[lag:lag + n]
        rs[lag] = sum(p * q for p, q in zip(head, tail)) / (math.sqrt(e0 * sum(v * v for v in tail)) + 1e-9)
    bl = max(rs, key=rs.get)
    best = rs[bl]
    half = [lg for lg in range(bl // 2 - 1, bl // 2 + 2) if lg in rs]
    if half and max(rs[lg] for lg in half) >= 0.85 * best:  # 自相关在半周期处也很高＝选成了两倍周期（低一个八度），改回去
        bl = max(half, key=rs.get)
    return SR / bl if best > 0.55 and bl else None


def word_pitch(src, words, a, b):
    """[a, b] 内每个字的音高（半音，100 Hz = 0；没测出为 None）。"""
    x = _pcm(src, a, b)
    out = []
    for w in words:
        c = (w["s"] + w["e"]) / 2
        f = f0_at(x, int((c - a) * SR) - 160)
        out.append(12 * math.log2(f / 100.0) if f else None)
    return out


def two_means(vals):
    """一维 2-均值：返回 (低中心, 高中心, 合并标准差)。"""
    v = sorted(vals)
    m0, m1 = v[len(v) // 4], v[3 * len(v) // 4]
    for _ in range(20):
        g0 = [x for x in v if abs(x - m0) <= abs(x - m1)]
        g1 = [x for x in v if abs(x - m0) > abs(x - m1)]
        if not g0 or not g1:
            break
        m0, m1 = sum(g0) / len(g0), sum(g1) / len(g1)
    g0 = [x for x in v if abs(x - m0) <= abs(x - m1)]
    g1 = [x for x in v if abs(x - m0) > abs(x - m1)]
    var = (sum((x - m0) ** 2 for x in g0) + sum((x - m1) ** 2 for x in g1)) / max(1, len(v))
    return m0, m1, math.sqrt(var), len(g0), len(g1)


def voices(pitches):
    """逐字音高 → 两类说话人标签（0 低、1 高）。分不开返回 {"ok": False, "why"}。"""
    vals = [p for p in pitches if p is not None]
    if len(vals) < 12:
        return {"ok": False, "why": f"能测出音高的字太少（{len(vals)} 个）", "sep": None}
    m0, m1, sd, n0, n1 = two_means(vals)
    sep = m1 - m0
    if sep < SEP_MIN or min(n0, n1) < 0.08 * len(vals) or sep < 2.0 * sd:
        return {"ok": False, "why": f"两人音高只差 {sep:.1f} 个半音，分不开", "sep": round(sep, 1)}
    raw = [None if p is None else (0 if abs(p - m0) <= abs(p - m1) else 1) for p in pitches]
    lab = []
    for i in range(len(raw)):  # 前后各 2 个能测出音高的字多数票：去掉倍频、半频的个别错
        win = [r for r in raw[max(0, i - 4):i + 5] if r is not None]
        near = [r for r in raw[max(0, i - 2):i + 3] if r is not None] or win
        lab.append(None if not near else (1 if sum(near) * 2 > len(near) else 0 if sum(near) * 2 < len(near) else raw[i]))
    last = next((x for x in lab if x is not None), 0)
    for i in range(len(lab)):
        if lab[i] is None:
            lab[i] = last
        last = lab[i]
    return {"ok": True, "labels": lab, "sep": round(sep, 1), "centers": [round(m0, 1), round(m1, 1)]}


def runs(times, labels, short=SHORT_RUN):
    """逐字标签 → 说话段 [[起, 止, 谁]]；短于 short 秒的插话并进前一段（第一段并进后一段）。"""
    out = []
    for (s, e), l in zip(times, labels):
        if out and out[-1][2] == l:
            out[-1][1] = e
        else:
            out.append([s, e, l])
    changed = True
    while changed and len(out) > 1:
        changed = False
        for i, r in enumerate(out):
            if r[1] - r[0] < short:
                if i > 0:
                    out[i - 1][1] = r[1]
                else:
                    out[1][0] = r[0]
                del out[i]
                changed = True
                break
        merged = []
        for r in out:
            if merged and merged[-1][2] == r[2]:
                merged[-1][1] = r[1]
            else:
                merged.append(r)
        out = merged
    return out


def viterbi(share, step, cost=SWITCH_COST):
    """嘴部帧差退路：share[k] = 右边那张脸的说话能量占比（0–1）。前后都看的两状态分段，返回每桶 0=左 1=右。"""
    if not share:
        return []
    sc = [[-(1 - share[0]), -share[0]]]
    back = []
    for k in range(1, len(share)):
        em = [-(1 - share[k]), -share[k]]
        row, bk = [], []
        for j in (0, 1):
            stay, sw = sc[-1][j], sc[-1][1 - j] + cost
            row.append(min(stay, sw) + em[j])
            bk.append(j if stay <= sw else 1 - j)
        sc.append(row)
        back.append(bk)
    j = 0 if sc[-1][0] <= sc[-1][1] else 1
    path = [j]
    for bk in reversed(back):
        j = bk[j]
        path.append(j)
    return path[::-1]


def map_voices(evidence):
    """evidence: [(声音类别, 右脸能量占比)]（所有分屏镜头里每个字一条）。返回 ({类别: 0 左 / 1 右}, 说明) 或 (None, 说明)。"""
    by = {0: [], 1: []}
    for c, sh in evidence:
        by[c].append(sh)
    m = {c: (sum(v) / len(v) if v else None) for c, v in by.items()}
    if m[0] is not None and m[1] is not None and len(by[0]) >= 3 and len(by[1]) >= 3:
        d = m[1] - m[0]
        if abs(d) >= 0.02:
            hi = 1 if d > 0 else 0
            return {hi: 1, 1 - hi: 0}, f"高音那位说话时右脸嘴动占比 {m[1]:.2f}、低音那位 {m[0]:.2f}"
        return None, f"两类声音说话时左右脸嘴动差不多（{m[0]:.2f} / {m[1]:.2f}），对不上"
    one = 0 if m[0] is not None else (1 if m[1] is not None else None)
    if one is not None and len(by[one]) >= 6 and abs(m[one] - 0.5) >= 0.06:
        side = 1 if m[one] > 0.5 else 0
        return {one: side, 1 - one: 1 - side}, f"分屏镜头里只有一位在说，嘴动占比 {m[one]:.2f}"
    return None, "分屏镜头里的字太少，判断不了谁是谁"


ID_MIN, ID_GAP = 0.45, 0.20   # 单人镜头认人：最像的那格相似度 ≥0.45，且比另一格高 ≥0.20 才认


def rgb_hist(src, t, box, bins=4):
    """t 秒那一帧 box=[x, y, w, h]（像素）区域的 RGB 直方图（bins³ 格，归一化）。取不到帧返回 None。"""
    x, y, w, h = (int(v) for v in box)
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", src, "-frames:v", "1", "-vf",
                        f"crop={w}:{h}:{x}:{y},scale=48:48", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    b, q = r.stdout, 256 // bins
    if len(b) < 3:
        return None
    hist = [0] * bins ** 3
    for i in range(0, len(b) - 2, 3):
        hist[(b[i] // q) * bins * bins + (b[i + 1] // q) * bins + b[i + 2] // q] += 1
    n = sum(hist)
    return [v / n for v in hist]


def hist_sim(a, b):
    return sum(min(x, y) for x, y in zip(a, b))


def mean_hist(hs):
    hs = [h for h in hs if h]
    return [sum(v) / len(hs) for v in zip(*hs)] if hs else None


def identify(h, panes):
    """单人镜头直方图 h 和分屏两格的平均直方图 panes={0: 左, 1: 右} 比：返回 (0/1/None, 两格相似度)。"""
    if not h or not panes or any(panes.get(k) is None for k in (0, 1)):
        return None, None
    s = [hist_sim(h, panes[0]), hist_sim(h, panes[1])]
    best = 0 if s[0] >= s[1] else 1
    ok = s[best] >= ID_MIN and s[best] - s[1 - best] >= ID_GAP
    return (best if ok else None), [round(x, 2) for x in s]


def tag_people(plans, src, iw, ih, eb):
    """所有片段的取景计划里，单人镜头对上左右哪一位（plans 是 [[镜头计划…], …]）。认出的单元 u[4] 写 0/1，
    镜头计划写 person / id_sim。没有分屏镜头就认不出（返回说明）。"""
    uh = int(ih * (1 - eb)) // 2 * 2
    panes = {0: [], 1: []}
    for sp in (x for ps in plans for x in ps):
        if sp.get("mid") is None or sp["layout"] == "card":
            continue
        a, b = sp["shot"]
        for t in (a + (b - a) * 0.3, a + (b - a) * 0.7):
            for k, (lo, hi) in enumerate(sp["panes"]):
                panes[k].append(rgb_hist(src, t, [lo, 0, max(2, hi - lo), uh]))
    ref = {k: mean_hist(v) for k, v in panes.items()}
    if not ref[0] or not ref[1]:
        return "没有分屏双人镜头，单人镜头认不出是谁"
    n, known = 0, 0
    for sp in (x for ps in plans for x in ps):
        if sp.get("mid") is not None or sp["layout"] == "card":
            continue
        a, b = sp["shot"]
        h = mean_hist([rgb_hist(src, t, [0, 0, iw, uh]) for t in (a + (b - a) * 0.3, a + (b - a) * 0.7)])
        who, sims = identify(h, ref)
        sp["person"], sp["id_sim"] = who, sims
        for u in sp["units"]:
            u[4] = who
        n += 1
        known += who is not None
    return f"单人镜头 {n} 个，按背景颜色认出 {known} 个"


def lag_report(expect, shown):
    """H13：expect = [[起, 止, 谁]]（声音判断的说话段，已去掉短插话）；shown(t) → 画面对着谁（None＝不是分屏）。
    返回 {"switches", "lags", "wrong"}：每次换人画面晚多少秒、画面对着不说话的人共几秒。"""
    lags, wrong = [], 0.0
    for i, (s, e, who) in enumerate(expect):
        t, step = s, 0.05
        first_ok = None
        while t < e:
            sw = shown(t)
            if sw is not None and sw != who:
                wrong += step
            elif sw == who and first_ok is None:
                first_ok = t
            t += step
        if i and shown(s) is not None:
            lags.append(round((first_ok if first_ok is not None else e) - s, 2))
    return {"switches": len(lags), "lags": lags, "wrong": round(wrong, 2)}
