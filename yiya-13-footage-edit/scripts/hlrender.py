#!/usr/bin/env python3
"""高光片段渲染＋H1–H13 机检（highlight.py render 调用）。只用 Python 标准库＋ffmpeg＋osascript。

每条片段 × 每个平台 × 每种顺序出一个成片：
  clipNN_<平台>_hook_vN.mp4  钩子前置版：最有冲击力的一句挪到开头、正文里去掉（课稿 L2463剪出来挪到开头）；hookcopy 为复制版
  clipNN_<平台>_orig_vN.mp4  原序版
H1–H13 能机检的机检，判断不了的标 ⚠ 交人看；分数只排序，最后交学员挑。
字幕先过模型校对（hlcaps：原片烧录字幕 OCR 为首要依据）；画面上加标题、名字条、金句、出处（hloverlay，透明 PNG 叠加，picks.json 可关）。
接缝（2026-12-04 第三轮盲评 Q1 17.3 秒跳剪）：钩子段和正文之间加 0.3 秒停顿（定格叠化、声音静音）；原片自带的跳剪、
同一个人换机位（单人特写切到分屏同一人）加 0.2 秒叠化，不加时长、声画不错位。
"""
import os
import re
import shutil
import time

import highlight as hl
import hlcaps
import hloverlay
import hlspeaker
import reframe

FADE = 0.03
SEAM_GAP = 0.3     # 钩子段与正文、正文与正文之间的停顿（秒）
JUMP_FADE = 0.2    # 原片跳剪、同一人换机位的叠化（秒）


def measure(path):
    """响度：优先用 audio-cut 的 mixlib.measure；没有就自己用 ebur128 测。返回 {"I", "TP"}。"""
    if hl.mixlib and hasattr(hl.mixlib, "measure"):
        m = hl.mixlib.measure(path)
        return {"I": m.get("I"), "TP": m.get("TP")}
    r = hl.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"])
    tail = r.stderr[r.stderr.rfind("Summary:"):]
    i = re.search(r"I:\s+(-?[\d.]+|-inf) LUFS", tail)
    p = re.search(r"Peak:\s+(-?[\d.]+|-inf) dBFS", tail)
    f = (lambda m: float(m.group(1)) if m and m.group(1) != "-inf" else None)
    return {"I": f(i), "TP": f(p)}


def seg_audio(src, a, b, p):
    d = b - a
    af = f"afade=t=in:d={FADE},afade=t=out:st={max(0.0, d - FADE):.3f}:d={FADE},aresample=48000,apad=whole_dur={d:.4f},atrim=0:{d:.4f}"
    r = hl.run(reframe.FF + ["-ss", f"{a:.4f}", "-i", src, "-t", f"{d:.4f}", "-vn", "-af", af, "-ac", "2", "-c:a", "pcm_s16le", p])
    if r.returncode:
        raise RuntimeError(f"截声音失败：{r.stderr.strip()[-200:]}")


def units_for(shot_plans, a, b):
    """取景计划里落在 [a, b] 的单元：[[a, b, layout, x, crop, k, lf, 画面上是谁, 镜头号], ...]。
    段落开头不到 0.3 秒的同镜头碎片并进后一个单元（钩子段从换人那一刻起时，不闪一下上一位）。"""
    out = []
    for sp in shot_plans:
        for u in sp["units"]:
            s, e = max(a, u[0]), min(b, u[1])
            if e - s > 1e-3:
                out.append([s, e, sp["layout"], u[2], sp["crop"], sp.get("k", 1.0), u[3], u[4], id(sp)])
    if len(out) > 1 and out[0][1] - out[0][0] < 0.3 and out[0][8] == out[1][8]:
        out[1][0] = out.pop(0)[0]
    return out


def seam_joins(units, jumps, base=0):
    """一段里的过渡：原片跳剪处把单元切开并叠化；镜头换了但画面上还是同一个人（单人特写 → 分屏同一位）也叠化。
    返回 (新单元表, {单元号（加 base）: ("fade", 秒)}, 叠化了几处跳剪)。"""
    out, joins, n = [], {}, 0
    for u in units:
        cuts = [t for t in jumps if u[0] + 0.3 < t < u[1] - 0.3]
        if out and u[8] != out[-1][8] and u[7] is not None and u[7] == out[-1][7]:
            joins[base + len(out)] = ("fade", JUMP_FADE)
        for t in cuts:
            out.append(u[:1] + [t] + u[2:])
            u = [t] + u[1:]
            joins[base + len(out)] = ("fade", JUMP_FADE)
            n += 1
        out.append(u)
    return out, joins, n


def hook_segs(clip, move=True):
    """钩子前置的段落表。move（默认）＝课稿 L2463把这句剪出来挪到时间线开头：钩子挪到开头，正文里去掉这句；
    move=False（hookcopy）＝钩子复制到开头、正文照旧（开头会听到两遍，作可选）。钩子不在正文区间里时两者一样。"""
    ha, hb = clip["hook"]
    s, e = clip["s"], clip["e"]
    if not move or hb <= s or ha >= e:
        return [[ha, hb], [s, e]]
    return [[ha, hb]] + [x for x in ([s, ha], [hb, e]) if x[1] - x[0] > 0.3]


OPEN_S = 3.0          # 开头看几秒
OPEN_FACE_H = 0.10    # 成片里脸高 ≥ 画面高 10% 才算「有人」（章节卡角落小头像实测约 6%，放宽取景的说话人约 25%）
OPEN_VOICE_DB = -35.0  # 前 3 秒 RMS 高于它算有声音（识别没出字时的兜底）


def opening(out, caps, w, h):
    """成片前 3 秒：有没有人脸（Vision）、有没有人说话（识别字幕＋音量兜底）、画面是不是静态图卡（帧差，只看上 62%，避开字幕）。"""
    tmp = out + ".open"
    os.makedirs(tmp, exist_ok=True)
    try:
        faces, err = reframe.detect_faces(reframe.grab_frames(out, [0.5, 1.5, 2.5], tmp))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    face = None if err else any(fh >= OPEN_FACE_H for f in faces if f for _, _, _, fh in f)
    mot = reframe.motion(out, 0, OPEN_S, [w, int(h * 0.62) // 2 * 2, 0, 0])
    r = hl.run(["ffmpeg", "-nostdin", "-hide_banner", "-t", f"{OPEN_S}", "-i", out, "-vn", "-af",
                "astats=metadata=1:reset=0,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-", "-f", "null", "-"])
    lv = re.findall(r"RMS_level=(-?[\d.]+|-inf)", r.stdout)
    rms = float(lv[-1]) if lv and lv[-1] != "-inf" else None
    words = [c for c in caps if c["s"] < OPEN_S]
    return {"face": face, "face_err": err, "motion": mot, "rms": rms, "speech": bool(words),
            "first": "".join(c["text"] for c in words)[:16]}


def open_check(op, faceless_source=False):
    """H11 开头 3 秒有人、有人说话、不是静态图卡。faceless_source＝整条都没脸（录屏、PPT），没脸只标 ⚠。"""
    if op is None:
        return ("H11", "—", "没查（无成片）")
    static = op["motion"] is not None and op["motion"] < reframe.STATIC_TH
    voice = op["speech"] or (op["rms"] is not None and op["rms"] > OPEN_VOICE_DB)
    mot = f"帧差 {op['motion']:.2f}" if op["motion"] is not None else "帧差没测出"
    say = f"说「{op['first']}」" if op["speech"] else ("有声音但没认出字" if voice else "没人说话")
    if op["face"] is None:
        return ("H11", "⚠", f"人脸检测没跑起来（{(op['face_err'] or '')[:40]}）；{say}；{mot}，请人看开头")
    if not op["face"] and static and not faceless_source:
        return ("H11", "❌", f"开头 3 秒是静态图卡（没有人脸、{mot}），像原片的过场／章节卡；{say}。"
                "请把起点挪到卡后第一句（plan 会自动挪；设了 keep_open 就自己换）")
    if not voice:
        return ("H11", "❌", f"开头 3 秒没人说话（{'有人脸' if op['face'] else '没有人脸'}、{mot}）；请换起点")
    if not op["face"]:
        if faceless_source:
            return ("H11", "⚠", f"原片本来没有人脸（录屏／PPT），{say}；{mot}，开头够不够抓人请人看")
        return ("H11", "❌", f"开头 3 秒没有人脸（{mot}），{say}；可能是空镜、过场或录屏画面，请换起点或确认")
    return ("H11", "✅", f"开头 3 秒有人脸、{say}；{mot}")


def checks(clip, kept, segs, plat, caps, words_by_seg, loud, sz, order, burn=True, op=None, faceless=False,
           h9=None, h12=None, h13=None, total=None):
    """返回 [(编号, 状态, 说明)]。状态：✅ 通过、⚠ 机器判断不了或有风险、❌ 不过。"""
    res = []
    text = clip["text"]
    head = "".join(w["t"] + w.get("p", "") for w in words_by_seg[0])  # 成片第一段（钩子前置版是钩子句）
    ref = hl.refer_start(head)
    sk = hl.weak_start(head)
    body_ref = hl.refer_start(text) if order in ("hook", "hookcopy") else None
    tail_note = f"；钩子之后接的正文以「{body_ref}」开头，有钩子垫着能懂，但请听一下" if body_ref else ""
    if ref:
        res.append(("H1", "❌", f"以「{ref}」开头，没有上文听不懂；请换起点或往前扩到说清对象的那句"))
    elif sk:
        res.append(("H1", "❌", f"开头是弱词「{sk}」（和后面连着说、剪不干净，没自动去掉）；请换起点"))
    else:
        res.append(("H1", "⚠" if body_ref else "✅", f"开头：「{hl.plain(head)[:14]}…」" + tail_note))
    first3 = "".join(ln["text"] for ln in caps if ln["s"] < 3.0)
    if order in ("hook", "hookcopy"):
        hd = segs[0][1] - segs[0][0]
        st = "✅" if hd <= 6.5 else "⚠"
        res.append(("H2", st, f"钩子前置 {hd:.1f} 秒：「{first3[:20]}」" + ("" if hd <= 6.5 else "（钩子超过 6 秒，偏长）")))
    else:
        lead = caps[0]["s"] if caps else 9
        res.append(("H2", "⚠" if lead <= 0.5 else "❌", f"原序：前 3 秒说「{first3[:20]}」，够不够钩人要人看"
                    + ("" if lead <= 0.5 else f"；开头 {lead:.1f} 秒没人说话")))
    tail = text.rstrip()[-1:]
    if tail in "？?":
        res.append(("H3", "❌", "以问句结尾，像开了新话题"))
    elif tail in hl.PUNCT_END or clip["gap_tail"] >= 0.4:
        res.append(("H3", "✅", f"末句「{hl.plain(text)[-12:]}」" + (f"，后面停顿 {clip['gap_tail']:.1f} 秒" if tail not in hl.PUNCT_END else "")))
    else:
        res.append(("H3", "⚠", f"末句「{hl.plain(text)[-12:]}」没有句末标点、后面停顿只有 {clip['gap_tail']:.2f} 秒，听一下是否说完"))
    gh, gt = clip["gap_head"], clip["gap_tail"]
    ok4 = gh >= hl.CUT_GAP_OK and gt >= hl.CUT_GAP_OK
    res.append(("H4", "✅" if ok4 else "⚠", f"起点前停顿 {gh:.2f} 秒、终点后停顿 {gt:.2f} 秒；切点都在字与字之间"
                + ("" if ok4 else "（停顿很短，切点可能听着急，听一下）")))
    dur = total if total is not None else sum(b - a for a, b in segs)
    lo, hi = plat["range"]
    res.append(("H5", "✅" if lo <= dur <= hi + 0.5 else "❌", f"{dur:.1f} 秒（{plat['name']} {lo}–{hi} 秒）"))
    if sz[1] == 0:
        res.append(("H6", "—", "没有可裁的人脸（去黑边放大或整画面卡片式），不判人脸位置"))
    else:
        r6 = sz[0] / sz[1]
        res.append(("H6", "✅" if r6 >= 0.9 else ("⚠" if r6 >= 0.7 else "❌"),
                    f"取样 {sz[1]} 帧里 {sz[0]} 帧人脸完整且在安全区（不压标题带）" + (f"；问题：{'；'.join(sz[2][:3])}" if sz[2] else "")))
    mx = max([hl.overlap(clip, o) for o in kept if o is not clip] or [0.0])
    res.append(("H7", "✅" if mx <= hl.DEDUPE else "❌", f"和其他条最大重叠 {mx:.0%}"))
    title = clip.get("title") or ""
    nums = set(re.findall(r"\d+", title)) - set(re.findall(r"\d+", text + (h9 or ("", "", ""))[1]))
    if not title:
        res.append(("H8", "—", "没写标题"))
    else:
        long_ = hlcaps.width(title) > hloverlay.TITLE_MAX
        res.append(("H8", "❌" if nums or long_ else "⚠", f"标题「{title}」" + (f"里的数字 {sorted(nums)} 原话里没有" if nums else "")
                    + (f"；超过 {hloverlay.TITLE_MAX} 字" if long_ else "") + ("" if nums or long_ else "：数字都在原话里；有没有说满要人看")))
    res.append(("H9",) + tuple(h9[:2]) if h9 else ("H9", "—", "没加字幕"))
    res = finish10(res, loud) + [open_check(op, faceless)]
    res.append(("H12",) + tuple(h12) if h12 else ("H12", "—", "没加标题和角标"))
    res.append(("H13",) + tuple(h13) if h13 else ("H13", "—", "没有分屏双人镜头，不用跟说话人"))
    return res


def finish10(res, loud):
    i, tp = loud.get("I"), loud.get("TP")
    ok10 = i is not None and abs(i - hl.TARGET_I) <= 1.0 and (tp is None or tp <= -1.0)
    res.append(("H10", "✅" if ok10 else "❌", f"响度 {i} LUFS、峰值 {tp} dB（目标 {hl.TARGET_I} ±1、峰值 ≤ -1）"))
    return res


def h13(shot_plans, segs, speech, react=None):
    """说话人跟随：分屏镜头里，按声音判断的说话段 vs 画面对着谁；单人镜头里原片给的是在听的人（反应镜头）单列。"""
    rs = sum(e - s for s, e in react or [])
    rnote = ("；原片反应镜头（单人镜头拍的是在听的人，原片这几秒没有说话人的画面，取景改不了，名字条不挂）："
             + "、".join(f"{hl.ts(s)}–{hl.ts(e)}" for s, e in react) + f" 共 {rs:.1f} 秒，嫌长就换一段或请学员看") if rs else ""
    sps = [sp for sp in shot_plans if sp.get("mid") is not None]
    if not sps:
        return ("⚠", "没有分屏双人镜头" + rnote) if rs >= 1.0 else None
    use = [sp for sp in sps if sp.get("expect")]
    if not use:
        why = (speech or {}).get("why") or (speech or {}).get("map_why") or "没有声音判断"
        return "⚠", f"分屏双人镜头按嘴部动作切人（{why}），机器量不了跟得对不对，请看 sheets/ 和开头结尾" + rnote

    def shown(t):
        sp = next((x for x in use if x["shot"][0] <= t < x["shot"][1]), None)
        if not sp:
            return None
        u = next((u for u in sp["units"] if u[0] <= t < u[1]), sp["units"][-1])
        return u[4]
    lags, wrong, n = [], 0.0, 0
    for a, b in segs:
        exp = [[max(a, s, sp["shot"][0]), min(b, e, sp["shot"][1]), w] for sp in use for s, e, w in sp["expect"]]
        exp = sorted(x for x in exp if x[1] - x[0] > 0.05)
        if exp:
            exp[0][0] = max(a, min(x["shot"][0] for x in use if x["shot"][1] > exp[0][0]))
        r = hlspeaker.lag_report(exp, shown)
        lags += r["lags"]
        wrong += r["wrong"]
        n += r["switches"]
    mx = max(lags or [0.0])
    avg = sum(lags) / len(lags) if lags else 0.0
    st = "✅" if mx <= 0.3 and wrong <= 0.5 else ("⚠" if mx <= 1.0 and wrong <= 1.5 else "❌")
    if st == "✅" and rs >= 1.0:
        st = "⚠"
    return st, (f"分屏镜头里说话人换了 {n} 次，画面跟上平均 {avg:.2f} 秒、最慢 {mx:.2f} 秒；画面对着不说话的人共 {wrong:.1f} 秒"
                f"（按声音判断：两人音高差 {speech.get('sep')} 个半音；{speech.get('map_why', '')}。量的是画面跟没跟上，声音判断本身要人看）" + rnote)


def voice_runs(speech, a, b, off):
    """[a, b] 里按声音判断的说话段，换成成片时间、说话人换成左右（0/1）：[(起, 止, 谁)]。"""
    vm = (speech or {}).get("map")
    ws = [w for w in (speech or {}).get("words", []) if a - 0.01 <= w[0] and w[1] <= b + 0.01]
    if not vm or not ws:
        return []
    return [(s - a + off, e - a + off, v) for s, e, v in hlspeaker.runs([(w[0], w[1]) for w in ws], [vm[w[2]] for w in ws])]


def render_one(src, meta, clip, kept, plat_key, order, shot_plans, eb, outdir, ver, fps, iw, ih, capres=None, speech=None,
               people=({}, None), tag_speech=None):
    plat = hl.PLATFORMS[plat_key]
    W, H = plat["w"], plat["h"]
    base = f"clip{clip['no']:02d}_{plat_key}_{order}_v{ver}"
    tmp = os.path.join(outdir, "_tmp_" + base)
    os.makedirs(tmp, exist_ok=True)
    try:
        segs = [[clip["s"], clip["e"]]]
        if order in ("hook", "hookcopy"):
            segs = hook_segs(clip, move=(order == "hook"))
        ovs, band = hloverlay.title_band(meta, clip, W, H, tmp)
        top_min = band + 12 if band else None
        gap = round(SEAM_GAP * fps) / fps
        uh = int(ih * (1 - eb)) // 2 * 2
        cuts = [sp["shot"][0] for sp in shot_plans]
        units, joins, auds, caps, wbs, off, shown, voice, njump = [], {}, [], [], [], 0.0, [], [], 0
        words = hl.jload(os.path.join(os.path.dirname(outdir), "words.json"))["words"]
        for k, (a, b) in enumerate(segs):
            if k:  # 接缝：停顿 gap 秒（画面定格叠化、声音静音），不硬接
                joins[len(units)] = ("gap", gap)
                sp_ = os.path.join(tmp, f"g{k}.wav")
                hl.run(reframe.FF + ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{gap:.4f}", "-c:a", "pcm_s16le", sp_])
                auds.append(sp_)
                off += gap
            jumps = reframe.jump_cuts(reframe.frame_diffs(src, a, b, [iw, uh, 0, 0]), cuts)
            us, jn, nj = seam_joins(units_for(shot_plans, a, b), jumps, len(units))
            joins.update(jn)
            njump += nj
            shown += [(u[0] - a + off, u[1] - a + off, u[7]) for u in us]
            voice += voice_runs(tag_speech or speech, a, b, off)
            units += us
            ap = os.path.join(tmp, f"a{k}.wav")
            seg_audio(src, a, b, ap)
            auds.append(ap)
            wbs.append([w for w in words if w["s"] >= a - 0.01 and w["e"] <= b + 0.01])
            caps += hlcaps.seg_caps(capres["chars"], a, b, off) if capres else []
            off += b - a
        caps = hlcaps.polish(caps)
        labels, how = people
        tags, react = hloverlay.tag_spans(shown, voice, labels)
        vp = os.path.join(tmp, "v.mkv")
        reframe.render_units(src, units, vp, fps, W, H, iw, ih, eb, top_min, joins)
        jp = os.path.join(tmp, "a.wav")
        ins = sum((["-i", p] for p in auds), [])
        cf = "".join(f"[{i}:a]" for i in range(len(auds))) + f"concat=n={len(auds)}:v=0:a=1[a]"
        r = hl.run(reframe.FF + ins + ["-filter_complex", cf, "-map", "[a]", "-c:a", "pcm_s16le", jp])
        if r.returncode:
            raise RuntimeError(f"拼声音失败：{r.stderr.strip()[-200:]}")
        pre = measure(jp)
        gain = (hl.TARGET_I - pre["I"]) if pre["I"] is not None else 0.0
        capsize = hl.CAP_SIZE
        # 画面下沿：字幕、名字条、金句都排在它下面（不压下巴、胸口和话筒），不进平台底部文案区
        fgb = [reframe.fit_top(u[4], W, H, u[5], top_min) + u[4][1] * W * u[5] / u[4][0] for u in units if u[2] == "fit"]
        fgb += [max(top_min or 0, (H - u[4][1] * W / iw) / 2) + u[4][1] * W / iw for u in units if u[2] == "card"]
        low = hloverlay.lower(meta, clip, W, H, tmp, max(fgb) if fgb else None, capsize, plat["cap_y"], plat["cap_max"],
                              labels if tags else {})
        cpath, font = reframe.caption_track(caps, off, os.path.join(tmp, "caps"), W, int(capsize * 2.2), capsize)
        burn = meta.get("captions", True)
        inputs = ["-i", vp, "-i", jp, "-f", "concat", "-safe", "0", "-i", cpath]
        fc = f"[0:v][2:v]overlay=0:{low['cap_y']}:eof_action=pass[v1]" if burn else "[0:v]null[v1]"
        last, n = "v1", 3
        for png, x, y in ovs + low["items"]:
            inputs += ["-loop", "1", "-i", png]
            fc += f";[{last}][{n}:v]overlay={x}:{y}:shortest=1[o{n}]"
            last, n = f"o{n}", n + 1
        for name, (png, y) in low["tags"].items():
            en = hloverlay.tag_enable(tags, name)
            if en:
                inputs += ["-loop", "1", "-i", png]
                fc += f";[{last}][{n}:v]overlay=0:{y}:shortest=1:enable='{en}'[o{n}]"
                last, n = f"o{n}", n + 1
        lim = 10 ** (hl.TARGET_TP / 20)
        fc += f";[1:a]volume={gain:.2f}dB,alimiter=limit={lim:.3f}:level=false,aresample=48000[a]"
        out = os.path.join(outdir, base + ".mp4")
        r = hl.run(reframe.FF + inputs + ["-filter_complex", fc, "-map", f"[{last}]", "-map", "[a]", "-t", f"{off:.3f}",
                                          "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
                                          "-r", f"{fps}", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out])
        if r.returncode:
            raise RuntimeError(f"合成失败：{r.stderr.strip()[-300:]}")
        loud = measure(out)
        sheet = os.path.join(outdir, "sheets", base + ".jpg")
        os.makedirs(os.path.dirname(sheet), exist_ok=True)
        step = max(1.0, off / 8)
        hl.run(reframe.FF + ["-i", out, "-vf", f"fps=1/{step:.2f},scale=216:-2,tile=8x1", "-frames:v", "1", sheet])
        sz = reframe.safe_zone(shot_plans, iw, ih, eb, W, H, band)  # 钩子段也在正文里，安全区按正文算一次即可
        op = opening(out, caps, W, H)
        faceless = all(sp["layout"] == "card" for sp in shot_plans)
        r9 = hlcaps.h9(capres, capres["text"], clip, burn) if capres else (("—", "没加字幕", []) if not burn else ("❌", "字幕没校对", []))
        r12 = hloverlay.h12(meta, clip, low, hloverlay.texts(meta, clip)["title"], tags, how, react, clip["text"])
        res = checks(clip, kept, segs, plat, caps, wbs, loud, sz, order, burn, op, faceless,
                     h9=r9, h12=r12, h13=h13(shot_plans, segs, speech, react), total=off)
        seams = [f"接缝停顿 {len(segs) - 1} 处（各 {gap:.2f} 秒）"] if len(segs) > 1 else []
        seams += [f"原片自带跳剪叠化 {njump} 处"] if njump else []
        return {"file": out, "sheet": sheet, "dur": round(off, 2), "font": font, "gain_db": round(gain, 2),
                "loud": loud, "checks": res, "layouts": sorted({u[2] for u in units}), "ocr_mismatch": r9[2],
                "tags": tags, "react": react, "seams": seams, "joins": len(joins),
                "why": [f"{ts_(sp['shot'][0])} {sp['layout']}：{sp['why']}" for sp in shot_plans]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def layout_notes(clip, r):
    """picks.json 的 layout 有没有生效、H6 不过怎么办：照实写给学员。"""
    out = []
    want = clip.get("layout")
    if want and want not in r["layouts"]:
        out.append(f"- ⚠ picks.json 指定了 layout:\"{want}\"，实际取景是 {'/'.join(r['layouts'])}："
                   + ("脸比竖屏取景框还宽（分屏双人、近景常见），铺满裁切会切掉半张脸，只能放宽取景；"
                      "想要整画面就改 \"card\"，想要一人占满竖屏只能拍摄时就用竖屏或单人机位" if want == "face" else "见上面取景理由"))
    h6 = next((c for c in r["checks"] if c[0] == "H6"), None)
    if h6 and h6[1] in ("⚠", "❌"):
        out.append("- H6 没过怎么办：先看 sheets/ 联系表里报出的那几秒，脸只是擦到右侧按钮区或底部文案区、五官没被挡，可以照常发；"
                   "真挡住了就在 picks.json 给这条设 layout:\"card\"（整画面＋模糊背景）重出，或换一段")
    return out


def ts_(t):
    return hl.ts(t)


def next_ver(work):
    """最大版本号＋1：学员删了旧版也不会重号、不会和留着的版本混。"""
    ns = [int(m.group(1)) for f in os.listdir(work) for m in [re.match(r"render_v(\d+)$", f)] if m]
    return max(ns, default=0) + 1


def speech_for(src, clips, words):
    """各条片段的逐字音高 → 两类说话人（hlspeaker.voices）。返回 {"ok", "words": [[起, 止, 类别]], "sep", "why"}。"""
    allw, pit = [], []
    for c in clips:
        ws = [w for w in words if c["s"] - 1 <= w["s"] and w["e"] <= c["e"] + 1]
        pit += hlspeaker.word_pitch(src, ws, max(0.0, c["s"] - 1.5), c["e"] + 1.5)
        allw += ws
    v = hlspeaker.voices(pit)
    if not v["ok"]:
        return {"ok": False, "why": v["why"], "sep": v.get("sep"), "words": []}
    return {"ok": True, "sep": v["sep"], "words": [[w["s"], w["e"], lab] for w, lab in zip(allw, v["labels"])]}


def clip_captions(loaded, clip, lines):
    """一条片子的校对后字幕（hlcaps.build）＋整条文字（H9 对照原片字幕用）。"""
    byn = {ln["n"]: ln for ln in lines}

    def wbl(n):
        return [w for w in byn.get(n, {}).get("words", []) if w["s"] >= clip["s"] - 0.01 and w["e"] <= clip["e"] + 0.01]
    res = hlcaps.build(loaded, clip["no"], wbl)
    res["text"] = "".join(c["c"] for c in res["chars"])
    return res


def render(work, only=None, platforms=("douyin", "xhs"), orders=("hook", "orig"), unproofed=False):
    work = os.path.abspath(work)
    pj = os.path.join(work, "plan.json")
    if not os.path.exists(pj):
        hl.die("没有 plan.json", "不知道切哪几段", "先跑 plan")
    p = hl.jload(pj)
    src = p["source"]
    before = hl.autocut.sha(src)
    if before != p["sha256"]:
        hl.die("原片和识别时的不是同一个文件（指纹不同）", "行号和时间对不上", "重新 prep")
    burn = p.get("captions", True)
    loaded = hlcaps.load(work) if burn else None
    if burn and not (loaded and loaded["proof"]) and not unproofed:
        hl.die("字幕还没校对（工作目录里没有 captions.json）", "语音识别的错字（数字、专名）会原样烧进成片",
               "读 captions_draft.md，照里面的规则写 captions.json 再 render；只想先看效果加 --unproofed（H9 判 ❌）")
    info = hl.autocut.probe(src)
    v = hl.autocut.vstream(info)
    if not v:
        hl.die("这个文件没有画面", "切竖屏高光需要视频", "纯音频播客请用 yiya-13-audio-cut")
    iw, ih = int(v["width"]), int(v["height"])
    fps = hl.autocut.fps_of(info)
    eb = p.get("exclude_bottom", 0.0)
    ver = next_ver(work)
    outdir = os.path.join(work, f"render_v{ver}")
    os.makedirs(outdir)
    t0 = time.time()
    words = hl.jload(os.path.join(work, "words.json"))["words"]
    lines = hl.build_lines(words)
    sel = [c for c in p["clips"] if not only or c["no"] in only]
    cache = {}
    speech = speech_for(src, sel, words)
    if speech["ok"]:  # 声音两类 ↔ 左右两张脸：所有分屏镜头一起对号（一条片子里只有一位在说时也能借别条的证据）
        ev = []
        for clip in sel:
            for sp in reframe.plan(src, clip["s"], clip["e"], iw, ih, eb, hl.PLATFORMS[platforms[0]]["aspect"],
                                   clip.get("layout"), dict(speech, map=None), cache):
                ev += sp.get("evidence") or []
        speech["map"], speech["map_why"] = hlspeaker.map_voices(ev)
        if not speech["map"]:
            speech["why"] = speech["map_why"]
    plans = {(c["no"], pk): reframe.plan(src, c["s"], c["e"], iw, ih, eb, hl.PLATFORMS[pk]["aspect"], c.get("layout"), speech, cache,
                                         hl.PLATFORMS[pk]["w"]) for c in sel for pk in platforms}
    speech["id_why"] = hlspeaker.tag_people(list(plans.values()), src, iw, ih, eb)  # 单人镜头里是左边还是右边那位
    tag_speech = speech
    if not speech.get("map") and not any(sp.get("mid") is not None for ps in plans.values() for sp in ps):
        # 单人口播（一个声音、没有分屏）：画面上有脸的就是这一位
        for sp in (x for ps in plans.values() for x in ps if x["layout"] != "card"):
            for u in sp["units"]:
                u[4] = 0
        tag_speech = {"map": {0: 0}, "words": [[w["s"], w["e"], 0] for c in sel for w in words if c["s"] <= w["s"] and w["e"] <= c["e"]]}
    talk = {0: 0.0, 1: 0.0}
    for w in tag_speech.get("words") or []:
        if tag_speech.get("map"):
            talk[tag_speech["map"][w[2]]] += w[1] - w[0]
    results, capinfo = [], {}
    for clip in sel:
        capres = clip_captions(loaded, clip, lines) if burn and loaded else None
        capinfo[clip["no"]] = capres
        ppl = hloverlay.people(p, clip, talk)
        for pk in platforms:
            ct = time.time()
            sp = plans[(clip["no"], pk)]
            for od in orders:
                if od in ("hook", "hookcopy") and not clip.get("hook"):
                    continue
                r = render_one(src, p, clip, p["clips"], pk, od, sp, eb, outdir, ver, fps, iw, ih, capres, speech, ppl, tag_speech)
                r.update(no=clip["no"], platform=pk, order=od, score=clip["score"], title=clip.get("title", ""),
                         reason=clip.get("reason", ""), seconds=round(time.time() - ct, 1))
                results.append(r)
                print(f"第 {clip['no']} 条 {pk} {od}：{r['dur']} 秒，"
                      f"{sum(1 for c in r['checks'] if c[1] == '✅')}/{len(r['checks'])} ✅", flush=True)
    after = hl.autocut.sha(src)
    hl.jsave({"source": src, "sha256_before": before, "sha256_after": after, "seconds": round(time.time() - t0, 1),
              "speech": {k: speech.get(k) for k in ("ok", "sep", "why", "map_why", "id_why")},
              "captions": {n: {k: (c or {}).get(k) for k in ("changes", "unsure", "blocked", "missing", "bad_breaks")} for n, c in capinfo.items()},
              "results": results}, os.path.join(outdir, "checks.json"))
    write_report(outdir, p, results, before == after, time.time() - t0, capinfo)
    return outdir, results


def write_report(outdir, p, results, same, secs, capinfo=None):
    md = [f"# 高光候选 · {os.path.basename(p['source'])}", "",
          f"原片指纹剪前剪后{'一致' if same else '**不一致**'}；用时 {secs / 60:.1f} 分钟；分数只用来排序，挑哪条由你定。",
          "✅ 机器查过 · ⚠ 机器判断不了或有风险、请你看 · ❌ 不过 · — 不适用", ""]
    mism = {}
    for r in results:
        mism.setdefault(r["no"], r.get("ocr_mismatch") or [])
    nm = sum(len(v) for v in mism.values())
    md += [f"**字幕**：{'以下 ' + str(nm) + ' 处成片字幕和原片字幕不一样，请核' if nm else '和原片字幕对过，没有不一样的（或原片没有字幕，见 H9）'}。"]
    for no, c in sorted((capinfo or {}).items()):
        if not c:
            continue
        md.append(f"- 第 {no} 条：改了 {len(c['changes'])} 处" + (f"（{'、'.join(a + '→' + b for _, a, b in c['changes'][:10])}）" if c["changes"] else "")
                  + (f"；拿不准 {len(c['unsure'])} 处：{'；'.join(c['unsure'][:5])}" if c["unsure"] else "")
                  + (f"；和原片字幕不一样：{'；'.join(f'成片「{x}」↔ 原片「{y}」' for x, y in mism.get(no, [])[:6])}" if mism.get(no) else ""))
    md += ["", "| 条 | 分 | 标题 | 时长 | 版本 | " + " | ".join(f"H{i}" for i in range(1, 14)) + " |", "|" + "---|" * 18]
    for r in results:
        st = {c[0]: c[1] for c in r["checks"]}
        md.append(f"| {r['no']} | {r['score']:.0f} | {r['title']} | {r['dur']}s | {hl.PLATFORMS[r['platform']]['name']}·"
                  f"{ {'hook': '钩子前置（挪）', 'hookcopy': '钩子前置（复制）'}.get(r['order'], '原序')} | " + " | ".join(st.get(f"H{i}", "") for i in range(1, 14)) + " |")
    md += ["", "H1 独立可懂·开头 / H2 前 3 秒 / H3 结尾完整 / H4 不切半句 / H5 时长 / H6 人脸在安全区 / H7 不重复 / "
           "H8 标题不夸大 / H9 字幕已校对、对照原片字幕 / H10 响度 -14 LUFS / H11 开头 3 秒有人在说话（不是过场卡） / "
           "H12 标题、名字条、出处、金句 / H13 画面跟住说话人（含原片反应镜头）", ""]
    seen = set()
    for r in results:
        if r["no"] not in seen:
            seen.add(r["no"])
            c = next(x for x in p["clips"] if x["no"] == r["no"])
            md += [f"## 第 {r['no']} 条 · {r['title']}（{r['score']:.0f} 分）", f"- 选它的理由（模型）：{r['reason']}",
                   f"- 原片位置 {hl.ts(c['s'])}–{hl.ts(c['e'])}，L{c['line_range'][0]}–L{c['line_range'][1]}",
                   f"- 脚本改动：{'；'.join(c['notes']) or '无'}", f"- 取景：{'；'.join(r['why'][:6])}"]
            md += layout_notes(c, r)
        md.append(f"### {os.path.basename(r['file'])}（{r['dur']} 秒，字体 {r['font']}，增益 {r['gain_db']} dB"
                  + (f"；{'；'.join(r['seams'])}" if r.get("seams") else "") + "）")
        md += [f"- {c[0]} {c[1]} {c[2]}" for c in r["checks"]]
    md += ["", "人工听审：未验证（请先看每条的前 3 秒和结尾，再决定发哪几条）"]
    open(os.path.join(outdir, "report.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")
