#!/usr/bin/env python3
"""音频剪辑（yiya-13-audio-cut）。只用 Python 标准库＋ffmpeg＋auto-editor（Mac 苹果识别／Windows whisper 模型），不联网、不上传。

  python3 -I audiocut.py clean  <音频或视频> --out <工作目录> [--model sh|bd] [--engine rnnoise|deepfilter] [--no-cut]
        # 48k 单声道 → 高通 80Hz → 降噪 → （先降噪再识别）识别＋找重说/语气词/停顿候选（复用 auto-cut 引擎）
  python3 -I audiocut.py render <工作目录> [--target podcast|short] [--format m4a|mp3|wav] [--speed 1.2] [--no-cut]
        # 按 decisions.json 剪（句级 auto-cut 规则＋句中按字删，剪点对到能量低点、15ms 交叉淡化，剪后重识别复核）→ 轻压缩 → 两遍响度 → final_vN
  python3 -I audiocut.py check  <工作目录> [--version N]     # 成品再识别（同 auto-cut）＋实测响度、真峰值、底噪
  python3 -I audiocut.py undo   <工作目录> 3 [5 ...]          # 「第 3 条别删」：编号含句中按字删的条目（wordcut.py）
  python3 -I audiocut.py mix    <人声或成片> --bgm <音乐> --source <来源> --license <许可> [--author 作者]
                                [--out 工作目录] [--target short|podcast] [--under -12] [--gap -5]
        # 三层声音的前两层：说话时 BGM 比人声低 12 dB、停顿 ≥1.5 秒抬到低 5 dB（数在 mixlib.BGM_*）；BGM 只用学员给的，并登记来源

原则：原文件只读（前后核对 sha256）；输出版本号只增；删不删由模型和学员在 decisions.json 里定（auto-cut 规则）；
降噪默认 RNNoise（ffmpeg 自带 arnndn，模型随 skill 带在 models/）；DeepFilterNet 只在学员自己装好、PATH 里找得到时才用。
"""
import argparse
import datetime
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import autocut  # noqa: E402  （副本，正本在 yiya-13-auto-cut）
import mixlib  # noqa: E402
import oscompat  # noqa: E402  （副本，正本在 yiya-13-auto-cut；Mac / Windows 差异）
import wordcut  # noqa: E402  （纯音频句中按字删：语气声、叠词口吃）
from avsync import window_rms  # noqa: E402  （副本，正本在 yiya-13-auto-cut）

MODELS = {"bd": "bd.rnnn", "sh": "sh.rnnn"}  # 默认 sh（语音＋录音噪声）：真素材与 bd 持平，宽带底噪下比 bd 多降约 20 dB（2026-12-03 实测）；bd（人声含笑声）备用
TARGETS = {"podcast": (-16.0, -1.0), "short": (-14.0, -1.5)}  # Apple Podcasts -16/-1（官方）；短视频行业惯例 -14/-1.5（国内无官方数字）
COMP = "acompressor=threshold=-24dB:ratio=2.5:attack=15:release=200"  # 轻压缩：只收大声，不抽吸
HIGHPASS = "highpass=f=80"
META = "audiocut.json"


def die(problem, effect, fix):
    sys.exit(f"出了什么问题：{problem}\n会怎样：{effect}\n下一步：{fix}")


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_meta(work):
    p = os.path.join(work, META)
    if not os.path.exists(p):
        die("这个工作目录还没跑过 clean", "不知道原文件和降噪结果在哪", "先跑 `audiocut.py clean <文件> --out <工作目录>`")
    return json.load(open(p, encoding="utf-8"))


def save_meta(work, meta):
    with open(os.path.join(work, META), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)


def next_n(work, stem):
    """最大版本号＋1：学员删了旧版也不会重号。"""
    ns = [int(m.group(1)) for f in os.listdir(work) for m in [re.match(re.escape(stem) + r"_v(\d+)\.(wav|m4a|mp3|mp4|json)$", f)] if m]
    return max(ns, default=0) + 1


# ---------- 底噪 ----------
def _pow_avg(vals):
    return round(10 * math.log10(sum(10 ** (v / 10) for v in vals) / len(vals)), 1) if vals else None


def noise_floor(path, ref_idx=None, pct=0.10):
    """底噪＝最安静的 10% 个 50ms 窗口的平均 RMS。ref_idx：用另一条（同一时间轴）挑出的窗口来量，前后对比才公平。"""
    w = window_rms(path)
    if not w:
        return None, []
    idx = ref_idx if ref_idx is not None else sorted(range(len(w)), key=lambda i: w[i])[:max(1, int(len(w) * pct))]
    return _pow_avg([w[i] for i in idx if i < len(w)]), idx


def clarity(path):
    """说话声比最安静处高多少 dB（75 分位窗口 RMS − 最安静 10% 的平均）。不受整体音量增益影响，
    剪辑前后、响度处理前后可以直接比；越大越干净。压短停顿后安静处变少，这个数会偏小一点。"""
    w = sorted(window_rms(path))
    if not w:
        return None
    return round(w[int(len(w) * 0.75)] - _pow_avg(w[:max(1, int(len(w) * 0.10))]), 1)


def lead_silence(path, floor, sec=1.0):
    """开口前有没有留静（课稿 L2233：开口前先留一两秒安静，降噪软件需要一段纯噪音样本）。"""
    w = window_rms(path)[: int(sec / 0.05)]
    return bool(w) and floor is not None and max(w) <= floor + 10


# ---------- clean ----------
def denoise(src, out, model="sh", engine="rnnoise", atten=20):
    """读入 → 48k 单声道 → 高通 80Hz → 降噪。engine=deepfilter 时要求 deep-filter 在 PATH 里（不替学员下载）。"""
    if engine == "deepfilter":
        exe = shutil.which("deep-filter")
        if not exe:
            die("PATH 里找不到 deep-filter（DeepFilterNet）", "没法用这个降噪器", "不加 --engine，用默认的 RNNoise（ffmpeg 自带，不用装）")
        tmp = out + ".in.wav"
        r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "48000", "-af", HIGHPASS,
                 "-c:a", "pcm_s16le", tmp])
        odir = out + ".df"
        r2 = run([exe, "-a", str(atten), "-D", "-o", odir, tmp]) if not r.returncode else r
        got = os.path.join(odir, os.path.basename(tmp))
        if r2.returncode or not os.path.exists(got):
            die(f"DeepFilterNet 处理失败：{(r2.stderr or '')[-160:]}", "这一步没做完，原文件没动", "不加 --engine 改用 RNNoise")
        os.replace(got, out)
        os.remove(tmp)
        shutil.rmtree(odir, ignore_errors=True)
        return f"DeepFilterNet（最多降 {atten} dB）"
    m = os.path.join(HERE, "models", MODELS[model])
    if not os.path.exists(m):
        die(f"降噪模型 {MODELS[model]} 不在 scripts/models/", "没法降噪", "重新安装本 skill，或加 --model 换另一个")
    m = oscompat.filter_path(m)  # Windows 的 C:\ 要写成 C\:/ 才不被滤镜语法拆开
    af = f"{HIGHPASS},arnndn=m='{m}'" if "'" not in m else f"{HIGHPASS},arnndn=m={m}"
    r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "48000", "-af", af,
             "-c:a", "pcm_s16le", out])
    if r.returncode:
        die(f"降噪失败：{r.stderr.strip()[-160:]}", "这一步没做完，原文件没动", "确认文件是音频或视频；把报错发给我")
    return f"RNNoise（{model} 模型）"


def clean(src, work, model="sh", engine="rnnoise", no_cut=False, asr="apple"):
    autocut.need("ffmpeg")
    src, work = os.path.abspath(src), os.path.abspath(work)
    if not os.path.isfile(src):
        die(f"找不到文件：{src}", "没法处理", "确认路径")
    os.makedirs(work, exist_ok=True)
    h0 = sha(src)
    n = next_n(work, "clean")
    out = os.path.join(work, f"clean_v{n}.wav")
    if os.path.abspath(out) == src:
        die("输出和原文件同名", "会覆盖原文件", "换一个工作目录")
    how = denoise(src, out, model, engine)
    before, idx = noise_floor(src)
    after, _ = noise_floor(out, idx)
    if sha(src) != h0:
        die("原文件指纹变了", "原文件可能被改动", "立刻停下，从备份恢复后告诉我")
    has_video = autocut.vstream(autocut.probe(src)) is not None
    meta = {"source": src, "sha256": h0, "has_video": has_video, "clean": out, "denoise": how, "model": model,
            "engine": engine, "no_cut": no_cut, "asr": asr,
            "noise_floor_db": {"before": before, "after": after, "how": "原文件最安静 10% 的 50ms 窗口，降噪后同一批窗口"},
            "lead_silence": lead_silence(src, before), "created": datetime.date.today().isoformat()}
    res = {"clean": out, "denoise": how, "noise_floor_before_db": before, "noise_floor_after_db": after,
           "lead_silence_ok": meta["lead_silence"]}
    if has_video:
        res["note"] = "这是视频：本 skill 只出声音；要剪画面口播请用 yiya-13-auto-cut，要给成片配乐用 mix"
    if not no_cut:  # 先降噪再识别：带噪时「嗯」会被听成别的字（R1 实测 1 例）
        _, words = autocut.transcribe(out, work, asr)
        cand = autocut.analyze(work)
        dec = wordcut.plan(work, out)  # 句中按字删的候选（纯音频才有，视频走 auto-cut 不按字删）
        res.update({"words": len(words), "phrases": len(cand["phrases"]), "retakes": len(cand["retakes"]),
                    "fillers": len(cand["fillers"]), "ask_short": len(cand["short_lines"]),
                    "long_pauses": len(cand["long_pauses"]), "warnings": cand["meta"]["warnings"],
                    "word_drop": len(dec.get("word_drop", [])), "word_ask": len(dec.get("word_ask", [])),
                    "word_listen": len(dec.get("word_listen", []))})
    save_meta(work, meta)
    print(json.dumps(res, ensure_ascii=False))
    return res


# ---------- render ----------
def render(work, target="podcast", fmt="m4a", speed=None, no_cut=False):
    work = os.path.abspath(work)
    meta = load_meta(work)
    ti, tp = TARGETS[target]
    if sha(meta["source"]) != meta["sha256"]:
        die("原文件和处理时不是同一个了", "按旧结果出片会对不上", "重新跑 clean")
    if no_cut or meta.get("no_cut"):
        n = next_n(work, "final")
        mid, cut_note = meta["clean"], "没剪（只降噪＋统一音量）"
    else:
        n = wordcut.render(work, speed)  # 句级沿用 auto-cut 规则＋句中按字删；先验声再出片，剪点 15ms 交叉淡化
        mid, cut_note = os.path.join(work, f"cut_v{n}.wav"), f"按决定剪（报告见 report_v{n}.md）"
        if os.path.exists(os.path.join(work, f"final_v{n}.{fmt}")):
            die(f"final_v{n} 已经存在", "会覆盖旧版", "检查工作目录，不要手动删版本号")
    out = os.path.join(work, f"final_v{n}.{fmt}")
    loud = mixlib.normalize(mid, out, ti, tp, pre_af=COMP)
    floor, cl = noise_floor(out)[0], {"source": clarity(meta["source"]), "final": clarity(out)}
    if sha(meta["source"]) != meta["sha256"]:
        die("原文件指纹变了", "原文件可能被改动", "立刻停下，从备份恢复后告诉我")
    rep = {"version": n, "final": out, "target": target, "cut": cut_note, "denoise": meta["denoise"],
           "loudness": loud, "noise_floor_db": {"source": meta["noise_floor_db"]["before"], "clean": meta["noise_floor_db"]["after"], "final": floor},
           "clarity_db": cl,
           "pass": abs(loud["I"] - ti) <= 1.0 and loud["TP"] <= tp}
    json.dump(rep, open(os.path.join(work, f"loudness_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    write_report(work, n, rep, meta)
    print(json.dumps({k: rep[k] for k in ("version", "final", "pass")} | {"I": loud["I"], "TP": loud["TP"],
                                                                         "warnings": loud["warnings"]}, ensure_ascii=False))
    return rep


def write_report(work, n, rep, meta):
    ti, tp = TARGETS[rep["target"]]
    L = rep["loudness"]
    lines = [f"\n## 声音处理（第 {n} 版成品：{os.path.basename(rep['final'])}）",
             f"- 降噪：{rep['denoise']}" + ("" if rep["cut"].startswith("没剪") else "；先降噪再识别"),
             f"- 底噪（最安静的地方有多吵，同一批位置量）：降噪前 {rep['noise_floor_db']['source']} dB → 降噪后 {rep['noise_floor_db']['clean']} dB",
             f"- 说话声比最安静处高：原文件 {rep['clarity_db']['source']} dB → 成品 {rep['clarity_db']['final']} dB（越大越干净；成品统一了音量、压短了停顿，不能直接比底噪）",
             f"- 响度：{L['I']:.1f} LUFS（目标 {ti}，差 1 以内算达标）；最高峰 {L['TP']:.1f} dBTP（不超过 {tp}）"
             f" → {'达标' if rep['pass'] else '没达标'}",
             f"- 做法：轻压缩后{'两遍响度（整体只加一个增益）' if L['mode'] == 'linear' else '测一次＋固定增益＋限幅'}",
             "- 开口前留静：" + ("有" if meta.get("lead_silence") else "没有（下次开口前先安静一到两秒，降噪更干净，课稿 L2233）")]
    lines += [f"- ⚠ {w}" for w in L["warnings"]]
    lines.append("- 听审：人工听审未验证（你还没亲耳听过；听完告诉我「我听过了」）")
    p = os.path.join(work, f"report_v{n}.md")
    head = "" if os.path.exists(p) else f"# 音频剪辑报告 第 {n} 版\n\n- 原文件：没动过（{os.path.basename(meta['source'])}）\n- 剪辑：{rep['cut']}\n"
    with open(p, "a", encoding="utf-8") as f:
        f.write(head + "\n".join(lines) + "\n")


# ---------- check ----------
def check(work, version=None):
    work = os.path.abspath(work)
    meta = load_meta(work)
    n = version or next_n(work, "final") - 1
    lp = os.path.join(work, f"loudness_v{n}.json")
    if not os.path.exists(lp):
        die(f"找不到第 {n} 版成品", "没有东西可查", "先跑 render")
    rep = json.load(open(lp, encoding="utf-8"))
    ti, tp = TARGETS[rep["target"]]
    m = mixlib.measure(rep["final"])
    res = {"version": n, "I": m["I"], "TP": m["TP"], "LRA": m["LRA"], "loudness_pass": abs(m["I"] - ti) <= 1.0 and m["TP"] <= tp,
           "source_unchanged": sha(meta["source"]) == meta["sha256"]}
    if os.path.exists(os.path.join(work, f"cut_v{n}.wav")):
        c = autocut.check(work, n)
        res.update({"kept_but_missing": c["kept_but_missing"], "leftover_retakes": c["leftover_retakes"], "cut_pass": c["pass"]})
        cw = os.path.join(work, f"check_v{n}", "words.json")
        if os.path.exists(cw):  # 剪后还剩几个独立的「呃／嗯」（只报数，不卡：对谈里的「嗯」可能是回应）
            res["fillers_left"] = wordcut.count_fillers(json.load(open(cw, encoding="utf-8"))["words"])
            res["joints"] = check_joints(work, n, json.load(open(cw, encoding="utf-8"))["words"])
            res["cut_pass"] = res["cut_pass"] and all(j["ok"] for j in res["joints"])
    res["pass"] = res["loudness_pass"] and res["source_unchanged"] and res.get("cut_pass", True)
    json.dump(res, open(os.path.join(work, f"audiocheck_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False))
    return res


def check_joints(work, n, out_words):
    """成品每一个剪点再对一次字（同 render 的验声，换成成品的整条识别）。加速过的成品时间轴变了，按原速剪辑表换算。"""
    cand = json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8"))
    dec = json.load(open(os.path.join(work, f"decisions_v{n}.json"), encoding="utf-8"))
    rr = json.load(open(os.path.join(work, f"cut_v{n}.ranges.json")))
    live = set(rr.get("word_cuts", []))
    cuts = [c for c in dec.get("word_drop", []) if c["id"] in live]
    drop = {d["id"] if isinstance(d, dict) else d for d in dec.get("drop", [])}
    src_words = json.load(open(os.path.join(work, "words.json"), encoding="utf-8"))["words"]
    out = os.path.join(work, f"cut_v{n}.wav")
    if float(rr.get("speed") or 1.0) != 1.0:
        return [{"n": 0, "ok": True, "note": "加速过的成品不做对字检查（出片前的验声已按原速查过每个剪点）"}]
    return wordcut.joint_checks(src_words, cand["phrases"], drop, rr["ranges"], cuts, out, out_words, work)


# ---------- mix ----------
def register_bgm(work, bgm, source, license_, author=""):
    """BGM 只用学员给的：登记来源和许可（和 footage-grab 的 sources.json 同一张表、同一组主字段）。"""
    if not source or not license_:
        die("BGM 没写来源或许可", "不知道能不能发、发到哪个平台", "告诉我这首音乐从哪来（链接或「自己做的」）、许可是什么（如「剪映曲库，仅限抖音」）")
    p = os.path.join(work, "sources.json")
    reg = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []
    rec = {"file": os.path.abspath(bgm), "sha256": sha(bgm), "kind": "bgm", "source_url": source, "author": author,
           "license": license_, "date": datetime.date.today().isoformat(), "used_by": "yiya-13-audio-cut mix"}
    if not any(r.get("sha256") == rec["sha256"] for r in reg):
        reg.append(rec)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(reg, f, ensure_ascii=False, indent=1)
    return rec


def voice_ranges(path, gap_merge=1.5):
    """说话区间：按声音能量找静音（门槛＝底噪＋12 dB，限在 -50～-30 dB），再合并 <1.5 秒的间隙。"""
    floor, _ = noise_floor(path)
    thr = max(-50.0, min(-30.0, (floor or -60.0) + 12))
    r = run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-vn", "-af", f"silencedetect=noise={thr:.0f}dB:d=0.3", "-f", "null", "-"])
    st = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", r.stderr)]
    en = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    dur = mixlib._duration(path)
    en += [dur] * (len(st) - len(en))
    return mixlib.speech_ranges({"silences": list(zip([max(0.0, s) for s in st], en)), "duration": dur}, gap_merge)


def mix(voice, bgm, source, license_, author="", work=None, target="short", under=mixlib.BGM_UNDER_DB, gap=mixlib.BGM_GAP_DB):
    voice, bgm = os.path.abspath(voice), os.path.abspath(bgm)
    for f in (voice, bgm):
        if not os.path.isfile(f):
            die(f"找不到文件：{f}", "没法配乐", "确认路径")
    work = os.path.abspath(work or os.path.splitext(voice)[0] + "-mix")
    os.makedirs(work, exist_ok=True)
    h_v, h_b = sha(voice), sha(bgm)
    rec = register_bgm(work, bgm, source, license_, author)
    has_video = autocut.vstream(autocut.probe(voice)) is not None
    n = next_n(work, "mix")
    vwav = os.path.join(work, f"mix_v{n}.voice.wav")
    r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", voice, "-vn", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", vwav])
    if r.returncode:
        die("读不出人声", "没法配乐", "确认文件有声音")
    rngs = voice_ranges(vwav)
    raw = os.path.join(work, f"mix_v{n}.raw.wav")
    try:
        d = mixlib.duck_mix(vwav, bgm, rngs, raw, under, gap)
        lo, hi = mixlib.BGM_UNDER_OK
        if d["under_measured_db"] is not None and not lo <= d["under_measured_db"] <= hi:  # 没落进 10.5–14：差多少补多少，再混一次
            first = d["under_measured_db"]
            os.remove(d.pop("bgm_track"))
            d = mixlib.duck_mix(vwav, bgm, rngs, raw, under + (first + under), gap)
            d["first_try_under_db"] = first
    except RuntimeError as e:
        die(str(e), "这一版没配出来，原文件没动", "换一首音乐，或把报错发给我")
    ti, tp = TARGETS[target]
    audio = os.path.join(work, f"mix_v{n}.m4a")
    loud = mixlib.normalize(raw, audio, ti, tp)
    out = audio
    if has_video:
        out = os.path.join(work, f"mix_v{n}.mp4")
        r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", voice, "-i", audio, "-map", "0:v:0", "-map", "1:a:0",
                 "-c:v", "copy", "-c:a", "copy", "-shortest", "-movflags", "+faststart", out])
        if r.returncode:
            die(f"把声音装回视频失败：{r.stderr.strip()[-160:]}", "只有配好乐的音频", f"先用 {audio}")
    if sha(voice) != h_v or sha(bgm) != h_b:
        die("原文件指纹变了", "原文件可能被改动", "立刻停下，从备份恢复后告诉我")
    for f in (raw, vwav, d.pop("bgm_track")):  # 中间文件（几百 MB 的无损 wav）用完就删
        os.remove(f)
    rep = {"version": n, "out": out, "bgm": rec, "speech_ranges": len(rngs), "duck": d, "loudness": loud,
           "pass": mixlib.BGM_UNDER_OK[0] <= (d["under_measured_db"] or 0) <= mixlib.BGM_UNDER_OK[1] and abs(loud["I"] - ti) <= 1.0 and loud["TP"] <= tp}
    json.dump(rep, open(os.path.join(work, f"mix_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"version": n, "out": out, "under_measured_db": d["under_measured_db"], "gap_measured_db": d["gap_measured_db"],
                      "I": loud["I"], "TP": loud["TP"], "pass": rep["pass"]}, ensure_ascii=False))
    return rep


def main():
    oscompat.ensure_utf8(__file__)
    ap = argparse.ArgumentParser(description="音频剪辑：降噪、去废话、统一响度、配 BGM")
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("clean"); a.add_argument("src"); a.add_argument("--out", required=True)
    a.add_argument("--model", choices=sorted(MODELS), default="sh"); a.add_argument("--engine", choices=["rnnoise", "deepfilter"], default="rnnoise")
    a.add_argument("--no-cut", action="store_true"); a.add_argument("--asr", default="apple")
    b = sp.add_parser("render"); b.add_argument("work"); b.add_argument("--target", choices=sorted(TARGETS), default="podcast")
    b.add_argument("--format", choices=["m4a", "mp3", "wav"], default="m4a"); b.add_argument("--speed", type=float)
    b.add_argument("--no-cut", action="store_true")
    c = sp.add_parser("check"); c.add_argument("work"); c.add_argument("--version", type=int)
    u = sp.add_parser("undo"); u.add_argument("work"); u.add_argument("numbers", type=int, nargs="+")
    m = sp.add_parser("mix"); m.add_argument("voice"); m.add_argument("--bgm", required=True)
    m.add_argument("--source", required=True); m.add_argument("--license", required=True); m.add_argument("--author", default="")
    m.add_argument("--out"); m.add_argument("--target", choices=sorted(TARGETS), default="short")
    m.add_argument("--under", type=float, default=mixlib.BGM_UNDER_DB); m.add_argument("--gap", type=float, default=mixlib.BGM_GAP_DB)
    ar = ap.parse_args()
    if ar.cmd == "clean":
        clean(ar.src, ar.out, ar.model, ar.engine, ar.no_cut, ar.asr)
    elif ar.cmd == "render":
        render(ar.work, ar.target, ar.format, ar.speed, ar.no_cut)
    elif ar.cmd == "check":
        sys.exit(0 if check(ar.work, ar.version)["pass"] else 2)
    elif ar.cmd == "undo":
        wordcut.undo(ar.work, ar.numbers)  # 编号＝报告里句级、字级合在一起的编号
    else:
        mix(ar.voice, ar.bgm, ar.source, ar.license, ar.author, ar.out, ar.target, ar.under, ar.gap)


if __name__ == "__main__":
    main()
