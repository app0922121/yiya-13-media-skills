#!/usr/bin/env python3
"""路线 B 的纯逻辑部分（不碰 ffmpeg，测试直接调）：逐字时间映射到粗剪成片、断句、字幕分行、
edit_plan.json 解析成时间线、G1/G2/G3/G5/G6/G8 的计划层检查、EDL 备用导出。

检查项编号对应 （本机评测底稿，未公开）/notes/R4-assemble.md §5（G1–G8）。判据都是写死的规则，
「这段画面配这句话对不对」只由模型写理由、打四档，脚本不替它判。
"""
import os
import re

from asmframe import (KEY_PAD, SUB_CHROMA, SUB_LUMA, SUB_SAT, SUB_SAT_LUMA, ZOOM_MAX, ZOOM_MIN, ZOOM_SLEW,  # noqa: F401
                      span_tags, sub_key, sub_mask, unsub, zoom_crop, zoom_frame, zoom_y_expr)

END_PUNCT = set("。？！?!")
PUNCT_RE = re.compile(r"[\s，,。？！?!、；;：:…“”\"'‘’（）()《》—\-·.]")
RELEVANCE = ["证明", "说明", "仅氛围", "无关"]      # ⚪ CapCut 指南「画面能否证明或讲清这句话」拆成四档
BROLL_MIN, BROLL_MAX = 1.5, 8.0                   # G6：来得及看懂（⚪ CapCut）；课稿 L2394「每 5 到 8 秒」
STATIC_MAX = 8.0                                  # G1：课稿 L2394 / L2405 自检「超过 8 秒没有变化」
SENT_GAP = 0.5
SUB_MAX_CHARS = 14
CHANGES = ["换景别", "弹花字", "切素材", "加音效", "画面特效"]  # 课稿 L2398–2402 五种变化
SUBS_GRID = (320, 180)                            # 烧录字幕检测用的小图尺寸（灰度）
SUBS_EDGE, SUBS_ROW, SUBS_HIT = 60, 0.06, 0.3     # 相邻像素差 >60 算一条笔画边；行里中段边密度 >6%；≥30% 的抽帧都有
CHANGE_MIN = 8.0                                  # 计划里的换画面在成片里实测的画面差（32×18 灰度平均差，0–255）；
                                                  # 实测同一镜头相邻帧 0–3.5，1.15 倍放大 ≥19，取 8 当「真的换了」
# 口播镜头标签（盲评 12-04：原片自带的贴题画面——写着原话的黄卡、本人对镜练习——被 B-roll 换掉了）。
# 取样帧用 Apple Vision 找脸、认字（assemble.py），这里只按写死的阈值判。阈值在 koubo_80s 上标定：
# 说话的大脸高 0.15–0.43（画面高），走向镜头的远景 0.09；无关的小字（墙上海报）面积 ≤0.004，举的字卡 ≥0.05。
FACE_BIG = 0.14         # 字幕带以上最大的脸高 ≥ 画面高 14% 才算「人正对镜头」
TEXT_BIG = 0.012        # 字幕带以上的字框总面积 ≥ 画面 1.2% 算「画面里有大字」（图卡、字卡、举牌、录屏）
TEXT_MIN_H = 0.035      # 字高不到画面 3.5% 的小字不计
COVERABLE = "说话"      # 只有这一类口播镜头能盖 B-roll
KEEP_ABOVE = 0.3        # 换景别护脸：人脸框上沿再往上留 0.3 个脸高（额头）。只留到框上沿时，推近后眼睛贴着画面顶（F12 实测）
# 素材里有人在说话（评测 12-04 P0：别的主播、嘉宾在动嘴，配的却是口播人的声音，像盗片）
FOOT_FACE = 0.12        # 素材里脸高 ≥ 画面高 12% 算「清楚的人脸」
MOUTH_TALK = 0.35       # 嘴部帧差÷(眼部帧差+0.3) 的中位数（reframe.mouth_motion）。实测说话的人 0.45–1.4，
                        # 分屏里没说话的那位 0.16–0.45（点头也会动）；取 0.35 宁可多拦，拦错了模型看图写 talking_ok
# 换景别吸附句界（第三轮盲评：推近切在「如果让我对着镜头 / 一口气……」句子中间，硬切进出显得生硬）
PHRASE_GAP = 0.25       # 相邻两字之间停顿 ≥0.25 秒、或前一个字带标点，算一处句界（口播里换气的地方）
CUT_LEAD = 0.10         # 剪点放在下一句第一个字前 0.1 秒（停顿不够长就放在停顿正中）——切在换气上，不切在字上
SNAP_WIN = 3.0          # 起止各自最多挪 3 秒去找句界；找不到就不挪，报告里提醒
SNAP_PUNCT = set("，,。？！?!、；;：:…")


def norm(s):
    return PUNCT_RE.sub("", s or "")


def map_words(words, ranges, speed=1.0):
    """auto-cut 的 words.json 是原片时间；cut_vN 按 ranges 顺序拼接（钩子可能被挪到最前）。
    把每个字映射到成片时间：落在第 k 段里的字，成片时间 = 前 k-1 段总长 + 段内偏移（再除以倍速）。
    不在任何保留段里的字（被剪掉的）丢弃。"""
    out, acc = [], 0.0
    for a, b in ranges:
        for w in words:
            if a - 1e-3 <= w["s"] < b:
                s = acc + (w["s"] - a) / speed
                e = acc + (min(w["e"], b) - a) / speed
                out.append({**w, "s": round(s, 3), "e": round(max(e, s + 0.01), 3)})
        acc += (b - a) / speed
    out.sort(key=lambda w: w["s"])
    return out


def sentences(words, gap=SENT_GAP):
    """按句末标点或 ≥gap 秒的空档断句；返回 [{"id","text","s","e","w0","w1"}]（w0/w1 是字下标，含头不含尾）。"""
    out, start = [], 0
    for i, w in enumerate(words):
        last = i == len(words) - 1
        brk = last or w.get("p", "")[:1] in END_PUNCT or words[i + 1]["s"] - w["e"] >= gap
        if brk:
            ws = words[start:i + 1]
            out.append({"id": f"s{len(out) + 1:02d}", "text": "".join(x["t"] + x.get("p", "") for x in ws),
                        "s": ws[0]["s"], "e": ws[-1]["e"], "w0": start, "w1": i + 1})
            start = i + 1
    return out


def sub_chunks(words, sents, max_chars=SUB_MAX_CHARS):
    """字幕分行：每句再按逗号或满 max_chars 字切开（字幕一行太长看不完）。返回 [{"text","s","e"}]。"""
    out = []
    for st in sents:
        cur = []
        for w in words[st["w0"]:st["w1"]]:
            cur.append(w)
            n = sum(len(x["t"]) for x in cur)
            p = w.get("p", "")[:1]
            if (p and p in "，,、；;：:" and n >= 4) or n >= max_chars:
                out.append(cur)
                cur = []
        if cur:
            out.append(cur)
    res = []
    for k, ws in enumerate(out):
        e = ws[-1]["e"]
        if k + 1 < len(out):
            e = max(e, min(out[k + 1][0]["s"], e + 0.3))
        res.append({"text": "".join(x["t"] for x in ws), "s": ws[0]["s"], "e": round(max(e, ws[0]["s"] + 0.05), 3)})
    return res


def cue_time(words, sent, cue):
    """「原话片段」在这句里第一次出现的位置 → 那个字的开始时间；找不到返回 None。"""
    ws = words[sent["w0"]:sent["w1"]]
    flat, owner = "", []
    for i, w in enumerate(ws):
        t = norm(w["t"])
        flat += t
        owner += [i] * len(t)
    k = flat.find(norm(cue))
    if k < 0 or not norm(cue):
        return None
    return ws[owner[k]]["s"]


def phrase_cuts(words, gap=PHRASE_GAP):
    """口播的句界剪点（秒），返回 (进点, 出点) 两个排好序的列表。句界＝第一个字前、最后一个字后，以及每处「停顿 ≥gap
    或前一个字带标点」的地方。进点在下一个字开头前 CUT_LEAD 秒，出点在上一个字结尾后 CUT_LEAD 秒（停顿不到
    2×CUT_LEAD 就都放在停顿正中）——剪点落在换气上，不切在字上，也不把一大段停顿拖进放大里。"""
    if not words:
        return [], []
    starts, ends = [words[0]["s"]], [words[-1]["e"]]
    for a, b in zip(words, words[1:]):
        g = b["s"] - a["e"]
        if g >= gap or (a.get("p", "")[:1] in SNAP_PUNCT and g >= 0):
            d = min(CUT_LEAD, max(g, 0) / 2)
            starts.append(round(b["s"] - d, 3))
            ends.append(round(a["e"] + d, 3))
    return sorted(set(starts)), sorted(set(ends))


def snap_span(at, dur, cuts, aroll_cuts=(), busy=(), tags=None, lo=BROLL_MIN, hi=BROLL_MAX, win=SNAP_WIN, total=None):
    """把 [at, at+dur] 的起止各自挪到最近的句界剪点（cuts＝phrase_cuts 的进点、出点）：时长仍在 lo–hi，中间不跨口播镜头切换（换景别跨镜头会放大
    另一个镜头），不碰别的画面层（busy＝已占的 [起, 止]），不新盖到原来没碰到的口播镜头类别（tags），也不让前后
    「画面没变化」的时长新超过 8 秒（只和口播镜头切换、别的画面层比；total＝口播总长）。
    返回 (起, 时长, 没吸附上的那一头「起点」/「终点」/"") 或 None（两头都找不到）。两头都吸附上的优先，再看挪得最少。"""
    end = at + dur
    before = set(labels_in(tags, at, dur)) if tags else set()
    best = None
    starts, ends = cuts
    ev = sorted({0.0, *aroll_cuts, *(t for a, b in busy for t in (a, b))} | ({total} if total else set()))

    def gaps(s, e):  # 起点离前一次变化、终点离后一次变化各多少秒
        prev = max([t for t in ev if t <= s + 1e-6] or [s])
        nxt = min([t for t in ev if t >= e - 1e-6] or [e])
        return s - prev, nxt - e
    g0 = gaps(at, end)
    for s, ms in [(c, 0) for c in starts if abs(c - at) <= win] + [(at, 1)]:   # 找不到句界的一头保持原样（罚分）
        for e, me in [(c, 0) for c in ends if abs(c - end) <= win] + [(end, 1)]:
            if ms and me:
                continue
            d = e - s
            if not lo - 1e-6 <= d <= hi + 1e-6:
                continue
            if any(s + 0.2 < c < e - 0.2 for c in aroll_cuts):
                continue
            if any(s < b - 0.02 and a < e - 0.02 for a, b in busy):
                continue
            if tags and not set(labels_in(tags, s, d)) <= before:
                continue
            if any(n > STATIC_MAX + 1e-6 >= o for n, o in zip(gaps(s, e), g0)):   # 原来没超 8 秒，挪完超了
                continue
            cost = abs(s - at) + abs(e - end) + 100 * (ms + me)
            if best is None or cost < best[0] - 1e-9:
                best = (cost, s, d, ("起点" if ms else "终点" if me else ""))
    return None if best is None else (round(best[1], 3), round(best[2], 3), best[3])


def resolve(plan, aroll, index):
    """edit_plan.json → 带绝对时间的画面层条目，并收集问题。返回 (items, blocks, warns)。
    条目：{"n","kind":"broll"|"zoom","line","text","at","dur","clip","in","relevance","reason","scale"}"""
    words, sents = aroll["words"], aroll["sentences"]
    by_id = {s["id"]: s for s in sents}
    cuts = phrase_cuts(words)
    band = band_of(plan, aroll)
    rows = band_rows(aroll, band) if band and aroll.get("h") else None
    clips = {c["id"]: c for c in index.get("clips", [])}
    blocks, warns, items = [], [], []
    raw = {}  # 计划里每段的原始 [起, 止]（吸附句界时要知道后面几段在哪）
    for kind in ("broll", "zoom"):
        for k, b in enumerate(plan.get(kind, []), 1):
            st = by_id.get(b.get("line"))
            at = cue_time(words, st, b["cue"]) if st and b.get("at") is None and b.get("cue") else b.get("at")
            if st and (at is not None or not b.get("cue")):
                at = float(st["s"] if at is None else at)
                raw[(kind, k)] = (at, at + float(b.get("dur") or min(BROLL_MAX, max(BROLL_MIN, st["e"] - at))))
    for kind in ("broll", "zoom"):
        for k, b in enumerate(plan.get(kind, []), 1):
            tag = f"{'B-roll' if kind == 'broll' else '换景别'} 第 {k} 段"
            st = by_id.get(b.get("line"))
            if st is None:
                blocks.append(f"{tag}：对应的句子 {b.get('line')} 不存在（先看 edit_plan.todo.json 里的句子表）")
                continue
            at = b.get("at")
            if at is None and b.get("cue"):
                at = cue_time(words, st, b["cue"])
                if at is None:
                    blocks.append(f"{tag}：原话片段「{b['cue']}」不在这句里：「{st['text']}」")
                    continue
            at = float(st["s"] if at is None else at)
            dur = float(b.get("dur") or min(BROLL_MAX, max(BROLL_MIN, st["e"] - at)))
            plan_at, plan_dur, snapped = at, dur, None
            if kind == "zoom" and b.get("snap", True):  # 换景别起止吸附句界（硬切落在换气上）；snap: false 可关
                busy = [(x["at"], x["at"] + x["dur"]) for x in items]
                busy += [v for (kd, kk), v in raw.items() if kd == "zoom" and kk > k]   # 后面还没吸附的换景别按计划时间算
                snapped = snap_span(at, dur, cuts, aroll.get("cuts", []), busy, aroll.get("tags"), total=aroll.get("dur"))
                if snapped:
                    at, dur, miss = snapped
                    if miss:
                        warns.append(f"{tag}：{miss}附近 {SNAP_WIN:.0f} 秒内没有句界（这句话中间没停顿），{miss}可能切在"
                                     "句子中间；看 review 图")
                else:
                    warns.append(f"{tag}（{at:.1f}–{at + dur:.1f} 秒）附近 {SNAP_WIN:.0f} 秒内找不到合适的句界，"
                                 "起止没挪，可能切在句子中间；看 review 图，或把 cue 换到一句话开头")
            it = {"n": k, "kind": kind, "tag": tag, "line": st["id"], "text": st["text"], "cue": b.get("cue", ""),
                  "at": round(at, 3), "dur": round(dur, 3), "reason": (b.get("reason") or "").strip()}
            if snapped:
                it["planned"] = [round(plan_at, 3), round(plan_dur, 3)]
                it["snap_miss"] = snapped[2]
            if kind == "broll":
                it.update({"clip": b.get("clip"), "in": float(b.get("in", 0.0)), "relevance": b.get("relevance"),
                           "crop_bottom": float(b.get("crop_bottom", 0.0))})
                if not 0 <= it["crop_bottom"] <= 0.4:
                    blocks.append(f"{tag}：crop_bottom（裁掉素材下沿烧录字幕的比例）要在 0–0.4 之间")
                c = clips.get(b.get("clip"))
                if c is None:
                    blocks.append(f"{tag}：素材 {b.get('clip')} 不在 footage_index.json 里")
                    continue
                if it["relevance"] not in RELEVANCE:
                    blocks.append(f"{tag}：相关度要写四档之一（{'/'.join(RELEVANCE)}）")
                elif it["relevance"] == "无关":
                    blocks.append(f"{tag}：自评「无关」——画面和「{st['text'][:20]}…」对不上，换一段或删掉（G2）")
                elif it["relevance"] == "仅氛围":
                    warns.append(f"{tag}：只是氛围画面，不证明也不说明这句话；有更贴的素材就换")
                if not it["reason"]:
                    blocks.append(f"{tag}：没写理由（要引用 footage_index 里的画面描述，G2）")
                seg = next((s for s in c.get("segments", []) if s["in"] - 1e-3 <= it["in"] < s["out"]), None)
                it["desc"] = (seg or {}).get("desc", "")
                if it["in"] < 0 or it["in"] + dur > c["dur"] + 0.05:
                    blocks.append(f"{tag}：截取 {it['in']:.1f}–{it['in'] + dur:.1f} 秒超出素材长度 {c['dur']:.1f} 秒")
                elif seg is None or not seg.get("usable", True):
                    blocks.append(f"{tag}：入点 {it['in']:.1f} 秒不在 {c['id']} 标为可用的区间里")
                elif not (seg.get("desc") or "").strip():
                    blocks.append(f"{tag}：{c['id']} 这一段还没写画面描述（先看联系表写 footage_index.json）")
                elif it["in"] + dur > seg["out"] + 0.05:
                    warns.append(f"{tag}：跨过了 {c['id']} 的镜头切换点 {seg['out']:.1f} 秒，后半段是另一个画面")
                if seg is not None and (seg.get("talking") or seg.get("talking_auto")):
                    it["talking"] = True
                    msg = (f"{tag}：{c['id']} 这段画面里有人在说话（嘴在动），配上口播的声音嘴型对不上，像盗片——"
                           "判「无关·穿帮」（G10）")
                    if seg.get("talking_ok"):
                        warns.append(f"{msg}；模型看图放行：{seg['talking_ok']}，发布前请再看一眼")
                    else:
                        blocks.append(msg + "，换一段没人张嘴说话的画面（看过确实没说话，在这段写 talking_ok: 理由）")
            else:
                it["scale"] = float(b.get("scale", 1.25))
                if not ZOOM_MIN <= it["scale"] <= ZOOM_MAX:
                    blocks.append(f"{tag}：放大倍数 {it['scale']} 超出 {ZOOM_MIN}–{ZOOM_MAX}"
                                  "（小于 1.15 倍成片里看不出换了景别）")
            _cover(it, labels_in(aroll.get("tags"), at, dur), b.get("cover_ok"), blocks, warns)
            if kind == "zoom":
                it["frame"] = b.get("frame", "face")
            if kind == "zoom" and band and aroll.get("w"):  # 放大后字卡最下一行会不会被新字幕压住（只提示）
                _, clash, _ = zoom_frame(aroll["w"], aroll["h"], it["scale"], band, rows, aroll.get("tags"), at, dur,
                                         it["frame"])
                if clash:
                    warns.append(f"{tag}：{clash}")
            if not BROLL_MIN - 1e-6 <= dur <= BROLL_MAX + 1e-6:
                blocks.append(f"{tag}：时长 {dur:.1f} 秒，要在 {BROLL_MIN}–{BROLL_MAX} 秒之间（G6）")
            if at + dur > aroll["dur"] + 0.05:
                blocks.append(f"{tag}：盖到了口播结尾之后（{at + dur:.1f} > {aroll['dur']:.1f} 秒）")
            items.append(it)
    items.sort(key=lambda x: x["at"])
    for a, b in zip(items, items[1:]):
        if b["at"] < a["at"] + a["dur"] - 0.02:
            blocks.append(f"{a['tag']} 和 {b['tag']} 在时间线上重叠（{b['at']:.1f} 秒）")
        if (a["kind"] == b["kind"] == "broll" and a["clip"] == b["clip"]
                and a["in"] < b["in"] + b["dur"] and b["in"] < a["in"] + a["dur"]):
            blocks.append(f"{a['tag']} 和 {b['tag']} 相邻却用了同一素材的同一段画面（G6）")
    used = [x for x in items if x["kind"] == "broll"]
    for i, x in enumerate(used):
        for y in used[i + 2:]:
            if x["clip"] == y["clip"] and x["in"] < y["in"] + y["dur"] and y["in"] < x["in"] + x["dur"]:
                warns.append(f"{x['tag']} 和 {y['tag']} 重复用了 {x['clip']} 的同一段画面")
    # G3：露脸的钩子句和结尾 CTA 不盖 B-roll（换景别还是本人画面，可以）
    protect = [by_id[i] for i in list(plan.get("hook", [])) + list(plan.get("cta", [])) if i in by_id]
    for x in used:
        for s in protect:
            if x["at"] < s["e"] - 0.05 and s["s"] < x["at"] + x["dur"] - 0.05:
                blocks.append(f"{x['tag']} 盖住了要露脸的{'钩子' if s['id'] in plan.get('hook', []) else '结尾'}句"
                              f"「{s['text'][:16]}…」（G3）")
    return items, blocks, warns


def _cover(it, labs, ok, blocks, warns):
    """只盖「人正对镜头说话」的口播镜头。B-roll 碰到别的镜头（有大字、静态图卡、没大脸）拦下；
    换景别只拦没有大脸的镜头，有大字的提醒放大会裁到字。ok＝模型看过 AROLL 联系表写的放行理由（拦变成提醒）。"""
    if "未知" in labs:
        warns.append(f"{it['tag']}：{it['at']:.1f} 秒附近没能自动判断口播画面（人脸、文字检测没跑起来），请看 AROLL 联系表确认")
    if it["kind"] == "broll":
        bad = sorted({x for x in labs if x not in (COVERABLE, "未知")})
        why = "原片这里本来就不是光露脸说话，换掉会丢掉贴题画面；B-roll 只盖人正对镜头说话的镜头"
    else:
        bad = sorted({x for x in labs if x in ("静态图卡", "没大脸")})
        why = "换景别是把本人放大，这里画面里没有本人的大脸"
        if "有大字" in labs:
            warns.append(f"{it['tag']}：这段口播画面里有大字（字卡、图卡），放大可能把字裁掉，看 review 图确认")
    if bad:
        msg = f"{it['tag']}（{it['at']:.1f}–{it['at'] + it['dur']:.1f} 秒）盖住了口播里「{'、'.join(bad)}」的镜头（G10）：{why}"
        if ok:
            warns.append(f"{msg}；模型看图放行：{ok}")
        else:
            blocks.append(msg + ("（挪到「说话」时段，或改用换景别）" if it["kind"] == "broll" else "（挪到有本人大脸的时段）"))


# ---------- 口播镜头标签 ----------
def frame_tag(faces, texts, band_frac=1.0):
    """一帧的人脸和文字（左上原点、归一化 [x, y, w, h]），只看字幕带以上（band_frac＝字幕带上沿÷画面高）。
    任一项检测失败（None）返回 None。"""
    if faces is None or texts is None:
        return None
    up = [f for f in faces if f[1] + f[3] / 2 < band_frac]
    fh = max([h for _, _, _, h in up] or [0.0])
    ta = sum(w * h for _, y, w, h in texts if y + h / 2 < band_frac - 0.01 and h >= TEXT_MIN_H)
    big = max(up, key=lambda f: f[3]) if up else None  # 换景别不切的线：人脸框上沿再往上 0.3 个脸高（Vision 的框从眉毛附近
    keep = round(max(0.0, big[1] - KEEP_ABOVE * big[3]), 3) if big and big[3] >= FACE_BIG else None  # 到下巴，留出额头）
    tb = max([y + h for _, y, w, h in texts if y + h / 2 < band_frac - 0.01 and h >= TEXT_MIN_H] or [None],
             key=lambda v: -1 if v is None else v)   # 画面里大字的最下沿（放大后会不会被推到字幕底下）
    return {"face_h": round(fh, 3), "text_area": round(ta, 4), "keep": keep,
            "text_bottom": None if tb is None else round(tb, 3)}


def label_of(tag, static=False):
    """口播一帧的类别：有大字（图卡、字卡、录屏）＞说话（大脸）＞静态图卡（没大脸、几乎不动）＞没大脸（空镜、演示、背影）。"""
    if tag is None:
        return "未知"
    if tag["text_area"] >= TEXT_BIG:
        return "有大字"
    if tag["face_h"] >= FACE_BIG:
        return COVERABLE
    return "静态图卡" if static else "没大脸"


def labels_in(tags, at, dur):
    """[at, at+dur] 里取样帧的类别；区间里一个取样都没有就用离中点最近的那个。没打标签（旧数据）返回 []。"""
    if not tags:
        return []
    inside = [x["label"] for x in tags if at + 0.1 <= x["t"] <= at + dur - 0.1]
    if inside:
        return inside
    mid = at + dur / 2
    return [min(tags, key=lambda x: abs(x["t"] - mid))["label"]]


def stretches(tags):
    """取样标签连成时段：[{"from","to","label"}]，相邻取样换类别时以两者中点为界。"""
    out = []
    for k, x in enumerate(tags):
        lo = 0.0 if k == 0 else (tags[k - 1]["t"] + x["t"]) / 2
        if out and out[-1]["label"] == x["label"]:
            continue
        if out:
            out[-1]["to"] = round(lo, 2)
        out.append({"from": round(lo, 2), "to": None, "label": x["label"]})
    if out:
        out[-1]["to"] = round(tags[-1].get("end", tags[-1]["t"]), 2)
    return out


def talking_of(face_hs, mouth):
    """素材一段里有没有人在说话：取样帧里过半有清楚的脸（≥FOOT_FACE），且最大那张脸的嘴部能量中位数 ≥ MOUTH_TALK。
    face_hs 里 None＝人脸检测没跑起来 → 返回 None（判断不了，交模型看图）。"""
    if not face_hs or any(f is None for f in face_hs):
        return None
    clear = sum(1 for f in face_hs if f >= FOOT_FACE)
    if clear * 2 < len(face_hs):
        return False
    return mouth is not None and mouth >= MOUTH_TALK


def band_text_check(orig, fin, w, h, rows=None, mask=None, th=200, near=3):
    """字幕带（w×h 灰度，原尺寸）：原字幕笔画（mask：每个像素算不算字，由 sub_mask 得出；没给就用亮度 ≥th），限在
    字幕行 rows 内，在成片里还在不在；字幕行以外（没有 rows 时：离字 near 像素以外）的底是不是暗的——B-roll 段字幕带
    垫了暗底，不该露出原片或素材的亮画面。返回 {"text_px","text_diff","bg_p95"}。"""
    n = min(len(orig), len(fin), w * h)
    r0, r1 = rows or (0, h - 1)
    text = [i for i in range(n) if (mask[i] if mask else orig[i] >= th) and r0 <= i // w <= r1]
    if rows:
        bg = [fin[i] for i in range(n) if not r0 <= i // w <= r1]
    else:
        close = set()
        for i in text:
            y, x = divmod(i, w)
            close.update((y + dy) * w + x + dx for dy in range(-near, near + 1) for dx in range(-near, near + 1))
        bg = [fin[i] for i in range(n) if i not in close]
    bg.sort()
    diff = sum(abs(fin[i] - orig[i]) for i in text) / len(text) if text else 0.0
    return {"text_px": len(text), "text_diff": round(diff, 1), "bg_p95": bg[int(len(bg) * 0.95)] if bg else 0}


def static_gaps(events, total, limit=STATIC_MAX):
    """事件（秒）排序去重后，相邻两次变化之间超过 limit 的空档。返回 [[起, 止], ...]。"""
    ev = sorted({0.0, round(total, 3), *[round(e, 3) for e in events if 0 < e < total]})
    return [[a, b] for a, b in zip(ev, ev[1:]) if b - a > limit + 1e-6]


def plan_events(items, aroll_cuts=()):
    ev = list(aroll_cuts)
    for x in items:
        ev += [x["at"], x["at"] + x["dur"]]
    return ev


def flower_idea(gap, words, plan):
    """8 秒空档又没有能盖的素材时，给「弹花字」一个能照做的建议：哪一秒、那句原话、弹哪几个字。
    弹哪几个字由模型挑（edit_plan.g1_ideas：[{"at": 秒, "text": "原话里连续的 2–12 个字"}]），脚本只核对两件事：
    字是不是这段空档里的原话（连续字串，不许改写）、时间点能不能把空档拆成两段都 ≤8 秒。模型没挑就只给句子和时间点。
    只是报告里的建议：成片里不加字（花字样式和时机交给 yiya-13-edit-plan 排，学员在剪映里加）。"""
    a, b = gap
    lo, hi = max(a, b - STATIC_MAX), min(b, a + STATIC_MAX)   # 在这里弹一次，空档两半都不超过 8 秒
    cuts = phrase_cuts(words)[0] + [words[-1]["e"] + 1] if words else []

    def phrase_at(t):
        segs = [(c, d) for c, d in zip(cuts, cuts[1:]) if c <= t < d] or [(t - 1, t + 1)]
        c, d = segs[0]
        ws = [w for w in words if c - 1e-3 <= w["s"] < d]
        return {"from": round(ws[0]["s"], 2) if ws else round(t, 2), "phrase": "".join(w["t"] for w in ws)}

    speech = norm("".join(w["t"] for w in words if a - 0.3 <= w["s"] < b + 0.3))
    for x in plan.get("g1_ideas") or []:
        t = float(x.get("at", -1))
        if not a <= t <= b:
            continue
        txt = norm(x.get("text", ""))
        why = ("" if 2 <= len(txt) <= 12 and txt in speech else "不是这段里的原话（要原样的连续字，2–12 个）")
        if not why and not lo - 1e-6 <= t <= hi + 1e-6:
            why = f"放在 {t:.1f} 秒拆不开这段（要在 {lo:.1f}–{hi:.1f} 秒之间，两半才都 ≤8 秒）"
        return {"at": round(t, 2), "text": None if why else x["text"], "bad": why or None, **phrase_at(t)}
    mid = (lo + hi) / 2
    starts = [w["s"] for w in words if lo <= w["s"] <= hi]
    t = min(starts, key=lambda s: abs(s - mid)) if starts else mid
    return {"at": round(t, 2), "text": None, "bad": None, **phrase_at(t)}


def suggest(gap, sents, plan, spare_clips, tags=None, words=None):
    """G1 超时空档建议用五种变化里的哪一种（给了 words 且不是切素材时，另附 flower_idea 花字建议）。固定规则（不另造判断，最后由模型和学员定）：
    空档里有不是「说话」的镜头（口播标签）→ 每个取样都有本人大脸就换景别，否则弹花字（B-roll 不能盖原片自带的画面）；
    空档落在钩子句或结尾句里（要露脸）→ 换景别；否则还有没用过的可用素材 → 切素材；都没有 → 换景别。
    弹花字、加音效、画面特效在剪映里加（yiya-13-edit-plan 排），始终列为备选。"""
    a, b = gap
    hit = [s for s in sents if s["s"] < b and a < s["e"]]
    face = set(plan.get("hook", [])) | set(plan.get("cta", []))
    in_face = any(s["id"] in face for s in hit)
    inside = [x for x in tags or [] if a <= x["t"] <= b]
    if inside and any(x["label"] != COVERABLE for x in inside):  # 有原片自带画面：B-roll 不能盖，没大脸也放大不了
        first = "换景别" if all(x.get("face_h", 0) >= FACE_BIG for x in inside) else "弹花字"
    else:
        first = "换景别" if in_face or not spare_clips else "切素材"
    out = {"from": a, "to": b, "len": round(b - a, 1), "lines": [s["id"] for s in hit],
           "text": " / ".join(s["text"][:24] for s in hit), "suggest": first,
           "also": [c for c in CHANGES if c != first], "spare": spare_clips[:3]}
    if words and first != "切素材":  # 没有能盖的素材：给出能照做的花字建议（只写进报告，不进成片）
        out["flower"] = flower_idea(gap, words, plan)
    return out


# ---------- 口播底部烧录字幕（评测 12-04：B-roll 和换景别都不能把原片字幕盖掉或裁掉） ----------
def subs_band(frames, w, h, edge=SUBS_EDGE, row_min=SUBS_ROW, hit_min=SUBS_HIT):
    """frames：若干张 w×h 灰度小图（bytes）。字幕的特征：画面下部一条横带里笔画边很密、集中在中段（两侧 15% 很少），
    而且大多数抽帧都在同一高度出现（字在变、位置不变）。只看下面 45%。
    返回 {"found", "rows":[首行, 末行]（小图行号）, "hit": 最高出现率}；没找到 found=False。规则写死，不猜内容。"""
    if not frames:
        return {"found": False, "rows": None, "hit": 0.0}
    lo, hi = int(w * 0.15), int(w * 0.85)
    y_start = int(h * 0.55)
    rate = []
    for y in range(y_start, h):
        n = 0
        for f in frames:
            row = f[y * w:(y + 1) * w]
            c = o = 0
            for x in range(w - 1):
                if abs(row[x + 1] - row[x]) > edge:
                    if lo <= x < hi:
                        c += 1
                    else:
                        o += 1
            cd, od = c / (hi - lo), o / (w - (hi - lo))
            if cd > row_min and od < cd * 0.5:
                n += 1
        rate.append(n / len(frames))
    runs, cur = [], None                    # 连续命中的行（允许中间断 1 行）
    for i, r in enumerate(rate):
        if r >= hit_min:
            if cur and i - cur[1] <= 2:
                cur[1] = i
            else:
                cur = [i, i]
                runs.append(cur)
    runs = [r for r in runs if 0.02 * h <= r[1] - r[0] + 1 <= 0.25 * h]  # 太薄是噪点，太厚是纹理（窗帘、书架）
    if not runs:
        return {"found": False, "rows": None, "hit": round(max(rate or [0]), 2)}
    a, b = runs[-1]  # 有几条时取最靠下的（字幕在最下面；上面的多半是大字标题）
    return {"found": True, "rows": [a + y_start, b + y_start], "hit": round(max(rate[a:b + 1]), 2)}


def band_top(rows, small_h, H, margin=0.3):
    """小图行号 → 原尺寸「字幕带上沿」像素（往上留字高 30%、至少 6 像素的余量，取偶数，yuv420p 要求）。"""
    top = rows[0] * H / small_h
    text_h = (rows[1] - rows[0] + 1) * H / small_h
    y0 = int(top - max(6.0, margin * text_h))
    return max(2, y0 - y0 % 2)


def band_of(plan, aroll):
    """这一版用的字幕带上沿（像素）或 None。计划里写了 subs_band（模型看过 AROLL 联系表确认/改过）就用计划的，
    写 null 表示没有字幕；没写就用 prep 的检测结果。"""
    if "subs_band" in plan:
        v = plan["subs_band"]
        return int(v["y0"]) if v else None
    sb = aroll.get("subs") or {}
    return int(sb["y0"]) if sb.get("found") else None


def jy_zoom_y(H, crop_y, scale):
    """剪映里换景别片段的 transform_y（半个画布高为 1，向上为正）：让原片第 crop_y 行落在画面顶端，和成片一致。"""
    return round(1 + (2 * crop_y / H - 1) * scale, 4)


def jy_place(W, H, area, fw, fh, crop_bottom=0.0, cover=True):
    """剪映里 B-roll 的 (scale, transform_y)，和成片取景一致。剪映默认把素材等比放进画布（fw×fh → Dw×Dh），
    素材先去掉下沿 crop_bottom，剩下的「有用部分」：cover=True 铺满上方 W×area（多出的居中裁掉），
    cover=False 整块放进 W×area（竖屏进横屏）；有用部分的中心放在 area 的中线上。transform_y 半个画布高为 1、向上为正。"""
    d = min(W / fw, H / fh)
    dw, dh = fw * d, fh * d
    uh = dh * (1 - crop_bottom)
    s = max(W / dw, area / uh) if cover else min(W / dw, area / uh)
    return round(s, 4), round(1 - area / H - dh * s * crop_bottom / H, 4)


def band_rows(ar, band):
    """原字幕所在的行（相对字幕带上沿，像素），由 prep 的字幕检测换算，上下各留 1/4 个字高（留多了会把字下面的白衣服毛边也抠进来，solo 实测）；检测结果和计划的 band 对不上就返回 None。"""
    sb = ar.get("subs") or {}
    if not sb.get("found") or not sb.get("rows"):
        return None
    k = ar["h"] / SUBS_GRID[1]
    r0, r1 = sb["rows"][0] * k, (sb["rows"][1] + 1) * k
    pad = (r1 - r0) / 4
    lo, hi = int(r0 - pad) - band, int(r1 + pad) - band
    return (lo, hi) if hi > 0 else None


def frame_delta(a, b):
    """两张同尺寸灰度小图的平均像素差（0–255）。"""
    n = min(len(a), len(b))
    return sum(abs(a[i] - b[i]) for i in range(n)) / n if n else 0.0


def seen_events(items, deltas, thr=CHANGE_MIN):
    """计划里每次换画面（进、出）在成片里实测的画面差；≥thr 才算 8 秒检查里的一次变化。
    deltas：{秒: 差值}。返回 (算数的时间点, [{"t","delta","seen"}])。"""
    rows, ok = [], []
    for t in sorted({round(t, 3) for t in plan_events(items)}):
        d = deltas.get(t)
        seen = d is not None and d >= thr
        rows.append({"t": t, "delta": None if d is None else round(d, 1), "seen": seen})
        if seen:
            ok.append(t)
    return ok, rows


def tc(sec, fps):
    f = int(sec * fps + 0.5)  # 四舍五入（round 是银行家舍入，2.5 秒×25 帧会落到 62）
    r = int(round(fps))
    return f"{f // (3600 * r):02d}:{f // (60 * r) % 60:02d}:{f // r % 60:02d}:{f % r:02d}"


def edl(title, events, fps):
    """CMX 3600 EDL（单轨一份；Premiere / Resolve 能导入）。events：[{"src","in","at","dur","av"}]。"""
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for k, e in enumerate(events, 1):
        lines.append(f"{k:03d}  AX       {e.get('av', 'V'):<5} C        {tc(e['in'], fps)} {tc(e['in'] + e['dur'], fps)} "
                     f"{tc(e['at'], fps)} {tc(e['at'] + e['dur'], fps)}")
        lines.append(f"* FROM CLIP NAME: {os.path.basename(e['src'])}")
        lines.append(f"* SOURCE FILE: {e['src']}")
        lines.append("")
    return "\n".join(lines)


def srt(chunks):
    def t(x):
        ms = int(round(x * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "\n".join(f"{k}\n{t(c['s'])} --> {t(c['e'])}\n{c['text']}\n" for k, c in enumerate(chunks, 1))


# ---------- 学员版报告（新手画像 12-04 P0：交给学员的报告不能有原始 JSON 和完整路径） ----------
REL_WORDS = {"证明": "能证明这句话", "说明": "把这句话演了出来", "仅氛围": "只是氛围，不太贴"}
FIX_WORDS = {"换景别": "把你放大一点换个景别", "切素材": "切一段别的画面", "弹花字": "在剪映里加一行花字",
             "加音效": "加个音效", "画面特效": "加个画面特效"}


def plain(msg):
    """检查提示转成学员能看的话：去掉 G1–G9 编号和字段名，学员→你。"""
    msg = re.sub(r"（G\d+[^）]*）", "", msg)
    msg = re.sub(r"(B-roll|换景别) 第 (\d+) 段", lambda m: f"第 {m.group(2)} 处{'配的画面' if m.group(1) == 'B-roll' else '放大'}", msg)
    for a, b in (("学员", "你"), ("talking_ok", "放行理由"), ("cover_ok", "放行理由"), ("crop_bottom", "裁下沿"),
                 ("footage_index.json", "素材清单"), ("AROLL 联系表", "口播截图"), ("按 frame: text 护字", "选了护住字卡"),
                 ('frame: "text"', "「护字」"),
                 ("frame: text", "「护字」"), ("cue", "起点那句话")):
        msg = msg.replace(a, b)
    return msg


def gap_line(x):
    """学员版报告里一处 8 秒空档：没有能盖的素材时，写清在哪一秒、哪句话、弹哪几个字。"""
    head = f"{x['from']:.0f}–{x['to']:.0f} 秒画面 {x['to'] - x['from']:.0f} 秒没变化"
    f = x.get("flower")
    if not f:
        return f"{head}：「{x['text'][:20]}」→ 建议{FIX_WORDS.get(x['suggest'], x['suggest'])}"
    ph, txt = f["phrase"], f.get("text") or ""
    i = ph.find(norm(txt)) if txt else -1          # 引原话时把挑出来的字放在引文中间，不被截掉
    a = max(0, i - max(0, 30 - len(txt)) // 2) if i >= 0 else 0
    say = f"{f['at']:.0f} 秒你说「{'…' if a else ''}{ph[a:a + 30]}{'…' if a + 30 < len(ph) else ''}」"
    pick = (f"弹花字「{f['text']}」（字是从你这句原话里挑的）" if f.get("text") else
            "从这句里挑 4–8 个最关键的字弹花字")
    alt = "；或者" + FIX_WORDS["换景别"] if x["suggest"] == "换景别" else ""
    return (f"{head}，素材里又没有能放这儿的画面 → 建议在 {say}时{pick}{alt}。花字的样式和出现时机用"
            "「剪辑方案」那一步（yiya-13-edit-plan）排好，再在剪映里加；成片里我没有替你加字")


def student_report(n, dur, items, g, warns, band, bgm, draft):
    """report_vN.md：成片多长、配了几段、每段对哪句、8 秒检查、哪里请学员看。只写文件名，不写路径和 JSON。"""
    nb = sum(1 for x in items if x["kind"] == "broll")
    nz = len(items) - nb
    g1, und = g.get("G1", {}), g.get("G4", {}).get("under_measured_db")
    L = [f"# 第 {n} 版成片说明", "",
         f"- **成片**：final_v{n}.mp4，{dur:.0f} 秒。",
         f"- **配了什么**：{nb} 段别的画面，{nz} 处把你本人放大一点换个景别；其余时间还是你原来的画面。",
         "- **声音**：全程是你自己的原声，一个字没换，素材自带的声音都关掉了"
         + (f"；配乐在你说话时比人声低约 {und:.0f} 分贝。" if bgm and und is not None else "。"),
         ("- **字幕**：你原片底下烧好的字幕一直保留，没有叠第二层"
          + ("；配别的画面那几秒，字幕下面垫了一条暗底，不会露出原片的画面。" if nb else "。")
          if band else f"- **字幕**：另外出了一份字幕文件 final_v{n}.srt，剪映里可以导入。")]
    gaps = g1.get("gaps") or []
    L.append("- **8 秒检查**（课稿要求画面最多 8 秒就要有变化）：" + ("通过。" if not gaps else f"有 {len(gaps)} 处没过，见下面。"))
    L += ["", "## 每段对的是哪句话", f"对照 review_v{n}.jpg 看：图里从左到右、从上到下就是下面的顺序。", "",
          "| # | 第几秒 | 对的那句话 | 换成了什么 | 配得贴不贴 |", "|---|---|---|---|---|"]
    for k, x in enumerate(items, 1):
        what = (x.get("desc") or "别的画面")[:18] if x["kind"] == "broll" else f"你本人放大 {x['scale']} 倍"
        rel = REL_WORDS.get(x.get("relevance"), "换个景别") if x["kind"] == "broll" else "换个景别"
        L.append(f"| {k} | {x['at']:.1f}–{x['at'] + x['dur']:.1f} | {x['text'][:22]} | {what} | {rel} |")
    look = [gap_line(x) for x in gaps]
    look += [f"{t:.1f} 秒那次换画面不明显，几乎看不出来" for t in g1.get("too_subtle") or []]
    look += [plain(w) for w in warns]
    if band and g.get("G9", {}).get("pass") is False:
        look.append("配画面那几秒，字幕好像没有完整留下来，请重点看")
    look.append("我还没替你从头到尾听一遍、看一遍，发之前请自己完整看一次")
    L += ["", "## 请你看一眼"] + [f"- {x}" for x in look]
    L += ["", "## 想自己在剪映里接着改",
          f"- 用 drafts 文件夹里的「{draft}」。**只能用电脑上的「剪映专业版」打开，手机剪映打不开。**",
          "- 用到的素材已经复制进这个草稿文件夹，整个文件夹一起复制就行；别只拷里面的某几个文件。",
          "- 这份草稿还没在真的剪映里打开过。打不开就直接用上面的成片发，不影响；导入步骤我一步步带你做。"]
    return "\n".join(L) + "\n"
