#!/usr/bin/env python3
"""路线 B 成片实测（assemble.py verify）：G1 场景切换、G3 人声没被换、G4 响度、G6 时长、G7 草稿结构、G8 开头、
G9 原字幕完整；写学员版 report_vN.md 和调试版 vN/debug_vN.md。1.2.1 从 assemble.py 拆出（assemble.py 到了 799 行）。"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jydraft  # noqa: E402
import planck  # noqa: E402
from asmutil import (BAND_DARK, TARGET_I, TARGET_TP, die, dump, frame_at, gray_at, import_shared, load_json,  # noqa: E402
                     next_version, probe, run, scene_cuts)


# ---------- verify ----------
def verify(work, version=None, quiet=False):
    work = os.path.abspath(work)
    n = version or (next_version(work) - 1)
    final, vd = os.path.join(work, f"final_v{n}.mp4"), os.path.join(work, f"v{n}")
    if not os.path.exists(final):
        die(f"没有第 {n} 版成片", "没法实测", "先跑 render")
    ar = load_json(os.path.join(work, "aroll.json"), "口播信息")
    plan = load_json(os.path.join(vd, "edit_plan.json"), "这一版的剪辑计划")
    index = load_json(os.path.join(work, "footage_index.json"), "素材索引")
    items, _, _ = planck.resolve(plan, ar, index)
    band = planck.band_of(plan, ar)
    audio = json.load(open(os.path.join(vd, "audio.json"), encoding="utf-8"))
    mix = import_shared("mixlib")
    fi = probe(final)
    g = {}
    # G1：成片实测场景切换 ∪ 计划里的换画面。换景别场景检测常认不出，所以计划事件也算——但要在成片里实测
    # 进出前后两帧（字幕带以上）真的变了（≥CHANGE_MIN）才算，免得 1.08 倍这种看不出的变化也被当成「变了」。
    cuts = scene_cuts(final)
    crop = f"crop={fi['w']}:{band}:0:0" if band else None
    fstep = 3.0 / (fi.get("fps") or 25)  # 前后各隔 3 帧取样（-ss 落到「不早于该时刻的第一帧」，隔 1 帧会两边取到同一侧）
    deltas = {round(t, 3): planck.frame_delta(gray_at(final, t - fstep, crop), gray_at(final, t + fstep, crop))
              for t in planck.plan_events(items) if fstep < t < fi["dur"] - fstep}
    seen, ev_rows = planck.seen_events(items, deltas)
    gaps = planck.static_gaps(cuts + seen, fi["dur"])
    g["G1"] = {"pass": not gaps, "measured_cuts": len(cuts), "max_static_s": round(max(
        [b - a for a, b in planck.static_gaps(cuts + seen, fi["dur"], 0)] or [0]), 1),
        "gaps": [planck.suggest(x, ar["sentences"], plan, [], ar.get("tags"), ar["words"]) for x in gaps],
        "plan_changes": ev_rows, "too_subtle": [r["t"] for r in ev_rows if not r["seen"]],
        "gaps_detector_only": planck.static_gaps(cuts, fi["dur"])}
    # G9：口播自带烧录字幕时，每段 B-roll / 换景别中间那一帧：原字幕笔画（planck.sub_mask）在成片里还在（平均差 ≤30），
    # B-roll 段字幕行以外是暗底（95% 分位亮度 ≤110，不露原片背景或素材的亮画面；换景别不压暗、不查）。原尺寸灰度比。
    if band:
        bw, bh = fi["w"], fi["h"] - band
        bc, rows = f"crop={bw}:{bh}:0:{band}", planck.band_rows(ar, band)
        rows = (max(0, rows[0]), min(bh - 1, rows[1])) if rows else None
        pad = min(planck.KEY_PAD, band)  # 和出片同一条抠字规则（连上方 pad 行一起认大块）
        mc, rs = f"crop={bw}:{pad + bh}:0:{band - pad},format=yuv444p,{planck.sub_mask(bw, bh, rows, pad)}", []
        for x in items:
            t = x["at"] + x["dur"] / 2
            rs.append(planck.band_text_check(gray_at(ar["path"], t, bc, (bw, bh)), gray_at(final, t, bc, (bw, bh)), bw, bh,
                                             rows, [m > 127 for m in gray_at(ar["path"], t, mc, (bw, bh))]))
        g["G9"] = {"pass": all((r["text_px"] < 20 or r["text_diff"] <= 30) and (x["kind"] == "zoom" or r["bg_p95"] <= 110)
                               for r, x in zip(rs, items)),
                   "band_y0": band, "per_item": rs}
    # G3：声音只来自口播（时长一致、成片未混 BGM 前的人声响度和口播原声差 ≤ 0.5 LU）；露脸句不盖由计划检查保证
    m_src, m_voice = mix.measure(ar["path"]), mix.measure(os.path.join(vd, "voice.wav"))
    protect = [s for s in ar["sentences"] if s["id"] in plan.get("hook", []) + plan.get("cta", [])]
    covered = [s["id"] for s in protect for x in items if x["kind"] == "broll"
               and x["at"] < s["e"] - 0.05 and s["s"] < x["at"] + x["dur"] - 0.05]
    g["G3"] = {"pass": abs(m_src["I"] - m_voice["I"]) <= 0.5 and abs(fi["dur"] - ar["dur"]) <= 0.1 and not covered,
               "voice_I_src": m_src["I"], "voice_I_render": m_voice["I"], "dur_src": round(ar["dur"], 2),
               "dur_final": round(fi["dur"], 2), "face_lines_covered": covered}
    # G4：说话时 BGM 比人声低 10.5–14 dB（mixlib.BGM_UNDER_OK 实测）＋成片 -14 LUFS ±1、真峰值 ≤ -1
    fm = mix.measure(final)
    und = audio.get("under_measured_db")
    g["G4"] = {"pass": (und is None or mix.BGM_UNDER_OK[0] <= und <= mix.BGM_UNDER_OK[1]) and abs(fm["I"] - TARGET_I) <= 1 and fm["TP"] <= TARGET_TP + 0.05,
               "bgm": bool(plan.get("bgm")), "under_measured_db": und,
               "per_range_worst_db": audio.get("per_range_worst_db"), "final_I": fm["I"], "final_TP": fm["TP"]}
    # G6：每段时长、相邻不重复（计划层已拦，这里如实列数）
    durs = [x["dur"] for x in items]
    g["G6"] = {"pass": all(planck.BROLL_MIN - 1e-6 <= d <= planck.BROLL_MAX + 1e-6 for d in durs),
               "count": len(durs), "min": min(durs, default=0), "max": max(durs, default=0)}
    # G7：草稿结构（剪映能否打开：本机没装剪映，未测）
    dpath = sorted(glob.glob(os.path.join(work, "drafts", f"*-v{n}")))
    want = ("video", "video", "video", "audio") if band else ("video", "video", "audio", "text")
    g["G7"] = jydraft.validate(dpath[-1], want) if dpath else {"ok": False, "problems": ["没找到这一版草稿"]}
    if band and any(t.startswith("text:") for t in g["G7"].get("tracks", [])):
        g["G7"]["ok"] = False
        g["G7"]["problems"].append("原片自带字幕，草稿却又加了字幕轨（会出两层字幕）")
    if g["G7"].get("media_outside_draft"):
        g["G7"]["ok"] = False
        g["G7"]["problems"].append("有素材没复制进草稿文件夹（挪了文件夹会媒体丢失）")
    g["G7"]["pass"] = g["G7"]["ok"]
    # G8：第一帧是口播本人、第一句是钩子
    first = ar["sentences"][0] if ar["sentences"] else {"id": "", "text": ""}
    g["G8"] = {"pass": first["id"] in plan.get("hook", []) and not any(x["at"] < 0.05 for x in items if x["kind"] == "broll"),
               "first_line": first["text"][:30]}
    # G2：每段 B-roll 截成片中间帧，拼成审片图，交模型对着原句打四档（脚本不判相关度）
    shots = []
    for k, x in enumerate(items, 1):
        p = os.path.join(vd, f"review_{k:02d}.jpg")
        if frame_at(final, x["at"] + x["dur"] / 2, p):
            shots.append(p)
    sheet = os.path.join(work, f"review_v{n}.jpg")
    if shots:
        cols = min(4, len(shots))
        rows = (len(shots) + cols - 1) // cols
        run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", os.path.join(vd, "review_%02d.jpg"), "-vf",
             f"tile={cols}x{rows}:padding=4:color=white", "-frames:v", "1", sheet])
    g["G2"] = {"pass": None, "note": "待模型看 review 图逐段打四档（证明/说明/仅氛围/无关）", "sheet": sheet}
    summary = {k: ("过" if v.get("pass") else ("待看" if v.get("pass") is None else "没过")) for k, v in sorted(g.items())}
    dump(g, os.path.join(vd, "verify.json"))
    wp = os.path.join(vd, "warns.json")
    warns = json.load(open(wp, encoding="utf-8"))["warns"] if os.path.exists(wp) else []
    draft = os.path.basename(dpath[-1]) if dpath else "—"
    # 学员版（report_vN.md，交付时 open）：大白话，不写 JSON 和路径（新手画像 12-04 P0）
    with open(os.path.join(work, f"report_v{n}.md"), "w", encoding="utf-8") as f:
        f.write(planck.student_report(n, fi["dur"], items, g, warns, band, plan.get("bgm"), draft))
    # 调试版（vN/debug_vN.md，给模型看，不给学员 open）
    lines = [f"# 拼成片调试记录 第 {n} 版（给模型看；学员看 report_v{n}.md）", "",
             f"- 成片 final_v{n}.mp4（{fi['dur']:.1f} 秒）；草稿 drafts/{draft}；EDL v{n}/track1-koubo.edl、"
             f"v{n}/track2-broll.edl；字幕 final_v{n}.srt",
             "- 原片和素材：没动过（指纹前后一致）",
             "- 剪映草稿：本机没装剪映，能不能打开未测；素材已复制进草稿 materials/（占位符相对路径）；"
             "学员导入照 references/jianying-import.md，开发者验收照 references/jianying-check.md",
             (f"- 口播原字幕：{band} 像素以下是烧录字幕带；B-roll 段字幕带压暗到 {BAND_DARK}、换景别段不压暗，原字幕都抠出叠回（G9）；"
              "草稿没加识别字幕轨（不然两层字幕），「原字幕带」轨是成片同一时刻的下沿那一条" if band else
              "- 口播原字幕：没有；剪映草稿带一条识别字幕轨"),
             "- 听审/看片：人工未验证", "", "## 检查（G1–G9）"]
    names = {"G1": "8 秒画面不变", "G2": "B-roll 对得上句子", "G3": "口播没被盖住", "G4": "BGM 不压人声",
             "G6": "每段 1.5–8 秒", "G7": "剪映草稿结构", "G8": "开头是钩子", "G9": "原字幕完整、字幕带不露底"}
    for k in sorted(g):
        lines.append(f"- {k} {names[k]}：{summary[k]}　" + json.dumps({a: b for a, b in g[k].items()
                                                                      if a not in ("pass", "gaps", "tracks", "plan_changes")},
                                                                     ensure_ascii=False)[:400])
    lines.append("- G5 素材来源：出片前已查（check.md）")
    lines += [f"- ⚠ {w}" for w in warns]
    for x in g["G1"]["gaps"]:
        f = x.get("flower") or {}
        lines.append(f"  - ⚠ {x['from']:.1f}–{x['to']:.1f} 秒画面没变：「{x['text']}」→ 建议{x['suggest']}"
                     + (f"；花字 {f['at']:.1f} 秒「{f.get('text') or '（模型没挑，g1_ideas）'}」" if f else "")
                     + (f"（{f['bad']}）" if f.get("bad") else ""))
    for t in g["G1"]["too_subtle"]:
        lines.append(f"  - ⚠ {t:.1f} 秒计划里换了画面，成片里几乎看不出变化（画面差 < {planck.CHANGE_MIN}），不算一次变化")
    lines += [f"- 换景别第 {x['n']} 段起止吸附句界：计划 {x['planned'][0]:.2f}+{x['planned'][1]:.2f} 秒 → "
              f"{x['at']:.2f}+{x['dur']:.2f} 秒（" + (f"{x['snap_miss']}附近没有停顿，没挪" if x.get("snap_miss") else
                                                    "进出硬切都落在换气处") + "）" for x in items if x.get("planned")]
    lines += ["", f"## 每段 B-roll（review_v{n}.jpg 从左到右、从上到下依次对应）", "| # | 秒 | 原句 | 画面 | 自评 | 理由 |",
              "|---|---|---|---|---|---|"]
    lines += [f"| {k} | {x['at']:.1f}–{x['at'] + x['dur']:.1f} | {x['text'][:24]} | {x.get('clip', '本人放大')} | "
              f"{x.get('relevance', '换景别')} | {x['reason'][:40]} |" for k, x in enumerate(items, 1)]
    with open(os.path.join(vd, f"debug_v{n}.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if not quiet:
        print(json.dumps(summary, ensure_ascii=False))
    return {"summary": summary, "g": g}
