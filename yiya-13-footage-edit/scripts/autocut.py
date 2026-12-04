#!/usr/bin/env python3
# 自动复制自 yiya-13-auto-cut/scripts/autocut.py（正本），勿手改；改正本后跑 python3 -I tools/sync_shared.py
"""一键粗剪口播（yiya-13-auto-cut）。只用 Python 标准库＋ffmpeg＋auto-editor，不联网、不上传。

  python3 -I autocut.py transcribe <视频> --out <工作目录> [--model apple|<ggml模型路径>]
  python3 -I autocut.py analyze   <工作目录>                 # 出 candidates.json/.md 和默认 decisions.json
  python3 -I autocut.py render    <工作目录> [--speed 1.2] [--audio-format m4a|wav|mp3]
        # 按 decisions.json 出 cut_vN、removed_vN、report_vN.md；视频出 .mp4，纯音频出音频（默认 .m4a，剪点 15ms 交叉淡化）
  python3 -I autocut.py check     <工作目录> [--version N]    # 成片再识别：该留的句子都在吗、还有重说吗、音画长度
  python3 -I autocut.py undo      <工作目录> 3 [5 ...]        # 学员说「第 3 条别删」：按报告编号恢复，语气词记进保留词表

原则：原片只读（写前写后核对指纹）；输出一律新版本号，不覆盖旧版；删不删由模型和学员在 decisions.json 里定，
拿不准的放 ask、默认不删；本脚本只找候选、按决定执行。重说判据借 ronaldtsecf/reel-auto-cut（MIT）与
QQTangBa/cangshu-koubo-video-skills（Apache-2.0）的做法，阈值只在合成测试素材上复核过；不含其代码文本。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oscompat  # noqa: E402  Mac / Windows 差异（识别模型、UTF-8、路径）
from avsync import audio_cut, silences, sync_check, voiced_len  # noqa: E402,F401  （静音门槛按素材自适应，见 avsync.silence_db）

PUNCT_END = set("。？！?!")
PUNCT_ALL = set("，,。？！?!、；;：:…")
FILLERS = {"嗯", "呃", "额", "啊", "哦", "唔", "那个", "这个", "就是", "然后", "就是说"}
KEEP_SHORT = {"第一", "第二", "第三", "第四", "第五", "第六", "第七", "第八", "第九", "第十", "首先", "其次", "最后",
              "对", "对的", "是的", "是", "没错", "好", "好的", "真的", "不是", "为什么", "比如"}
LEAD_ALWAYS = set("嗯呃唔")      # 句首这几个字几乎不组词，直接拆出来
LEAD_IF_PAUSE = set("额啊")       # 「额外」「啊呀」会组词：后面真停顿了（≥0.1 秒）才拆
PHRASE_GAP = 0.30      # 字间空档 ≥ 此值就断成新短语
SIM_SAME = 0.45        # 字二元组相似度 ≥ 此值算同一句的不同遍
SIM_SURE = 0.85        # 几乎一字不差才算有把握；改了措辞的重说和排比靠用字分不开，交给模型看意思
PREFIX_N = 5           # 开头 N 个字相同：可能是重说，也可能是排比，只当「拿不准」
SHORT_LAST = 0.6       # 最后一遍短于最长一遍的 60%：可能半截
FILLER_MAX_CHARS = 2
FILLER_MAX_DUR = 0.7
PAUSE_COURSE = 0.5     # 课稿 L2351：停顿超过 0.5 秒要处理
PAUSE_TARGET = 0.40    # 原本不超过约 0.4 秒的自然停顿原样保留
LEAD, TAIL = 0.12, 0.20  # 更长的停顿压到 开口前 0.12 + 说完后 0.20 ≈ 0.32 秒（不删光，也不吃字）
VOICED_MIN = 0.15      # 两句之间有超过此长度的声音却没识别出字：不压，请学员听
WORD_PAD = 0.08        # snap 往里收时离段里保留的字至少 80 毫秒（2026-12-04：句尾轻读的「视频」被收掉过）
FADE = 0.03
EXTS = ("mp4", "m4a", "wav", "mp3")  # 成片可能的扩展名：视频 mp4，纯音频按 --audio-format
REEL_GAP = 0.4         # 「剪掉的部分」合集里每条之间的黑场
LABEL_FAILS = []       # 本次合集里没烧上编号的条目（报告里如实写）
FPS_STEPS = [24000 / 1001, 24, 25, 30000 / 1001, 30, 50, 60000 / 1001, 60]  # 含 23.976/29.97/59.94，不把 NTSC 片改成整数帧率


def die(problem, effect, fix):
    sys.exit(f"出了什么问题：{problem}\n会怎样：{effect}\n下一步：{fix}")


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def need(tool):
    if not shutil.which(tool):
        die(f"本机找不到 {tool}", "没法识别或剪辑视频",
            "Mac 上运行 `brew install auto-editor`（会一并装好 ffmpeg）；Windows 见 README「Windows 安装」；装不了就改用手机版做法（SKILL.md「没有脚本时」）")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe(path):
    out = run(["ffprobe", "-v", "error", "-show_entries",
               "stream=codec_type,start_time,duration,avg_frame_rate,width,height,color_transfer,channels:format=duration",
               "-of", "json", path])
    if out.returncode:
        die(f"读不了这个文件：{path}", "后面所有步骤都做不了", "确认路径对、文件是视频或音频（mp4/mov/m4a/wav）")
    return json.loads(out.stdout)


def vstream(info):
    return next((s for s in info["streams"] if s["codec_type"] == "video"), None)


def fps_of(info):
    v = vstream(info)
    try:
        a, b = (v or {}).get("avg_frame_rate", "30/1").split("/")
        f = float(a) / float(b)
    except (ValueError, ZeroDivisionError):
        f = 30.0
    return min(FPS_STEPS, key=lambda x: abs(x - f))


def norm(s):
    return re.sub(r"[\s，,。？！?!、；;：:…\"“”'‘’（）()]", "", s)


def bigrams(s):
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def similarity(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    ga, gb = bigrams(a), bigrams(b)
    jac = len(ga & gb) / len(ga | gb)
    small = min(len(ga), len(gb))
    contain = len(ga & gb) / small if small else 0.0
    return round(max(jac, contain if small >= 3 else 0.0), 3)


def same_take(a, b):
    """返回 (是否可能是同一句的不同遍, 相似度, 原因)。开头相同但说法不同的只给真实相似度，不抬高把握。"""
    na, nb = norm(a), norm(b)
    if len(na) >= 2 and nb.startswith(na):
        whole = a.rstrip()[-1:] in PUNCT_END  # 前一句本身说完整了（「为什么？为什么我…」）：可能是故意的
        if len(na) >= 4 and not whole:
            return True, 1.0, "后一遍以前一遍开头（前一遍像半截）"
        s = similarity(a, b)  # 一字不差的两遍照旧按相似度算有把握；只是「开头相同」不抬高把握
        return True, max(s, 0.5), "后一句以前一句开头，但前一句很短或已说完整，可能是故意的重复"
    s = similarity(a, b)
    if len(na) >= PREFIX_N and len(nb) >= PREFIX_N and na[:PREFIX_N] == nb[:PREFIX_N]:
        return True, s, f"开头 {PREFIX_N} 个字相同（也可能是排比）"
    return s >= SIM_SAME, s, f"相似度 {s:.2f}"


# ---------- transcribe ----------
def transcribe(video, out_dir, model="apple"):
    need("auto-editor")
    need("ffprobe")
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    src = os.path.abspath(video)
    info = probe(src)
    st = {s["codec_type"]: float(s.get("start_time") or 0) for s in info["streams"]}
    warn = []
    if "audio" not in st:
        die("这个文件没有声音轨", "口播剪辑靠声音识别，没声音就没法判断", "换成带声音的原片")
    if "video" in st and abs(st["audio"] - st["video"]) > 0.02:
        warn.append(f"声音比画面晚 {st['audio'] - st['video']:.3f} 秒开始，剪完口型可能对不上；建议先在剪映里导出一遍再来")
    v = vstream(info)
    if v and v.get("color_transfer") in ("arib-std-b67", "smpte2084"):
        warn.append("这是 HDR 视频（苹果手机默认），剪出来的成片转成了普通画质，颜色可能发灰；介意的话拍摄时关掉 HDR")
    raw = os.path.join(out_dir, "words.raw.jsonl")
    model = oscompat.asr_model(model)  # Windows 没有苹果识别：换成 ~/.yiya/whisper/ 里的 whisper 模型
    if not model or (model != "apple" and not oscompat.whisper_cli()):
        die(*oscompat.NO_MODEL)
    lang = oscompat.asr_args(model)
    if model == "apple":
        r = run(["auto-editor", "whisper", src, model] + lang + ["--format", "json", "--split-words", "-o", raw])
    else:  # auto-editor 自带的 whisper 中文整句一行、没法按字剪，改用 whisper.cpp 逐字识别
        r = oscompat.whisper_words(src, raw, model)
    if (r.returncode or not os.path.exists(raw)) and model == "apple":
        r = whisper_chunked(src, raw, lang, float(info["format"]["duration"]), warn)  # 整条崩了就分段认
    if r.returncode or not os.path.exists(raw):
        die(f"语音识别失败（{(r.stderr or r.stdout).strip()[-160:]}）", "没有逐字时间，没法判断剪哪里",
            "苹果识别需要 macOS 26；旧系统或 Windows 下载一个 whisper 模型后加 `--model 模型路径`（见 README），或改用手机版做法")
    words = []
    for w in oscompat.read_words(raw):  # whisper 会把一个汉字拆成两段字节，这里接回去
        t = w.get("text", "").strip()
        s, e = w["start"] / 1000, w["end"] / 1000
        if t and all(c in PUNCT_ALL for c in t):
            if words:
                words[-1]["p"] = (words[-1].get("p", "") + t)[:2]
            continue
        if t:
            words.append({"t": t, "s": round(s, 3), "e": round(e, 3)})
    dur = float(info["format"]["duration"])
    meta = {"source": src, "sha256": sha(src), "duration": round(dur, 3), "model": model, "warnings": warn,
            "fps": fps_of(info) if v else None}
    json.dump({"meta": meta, "words": words}, open(os.path.join(out_dir, "words.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return meta, words


def whisper_chunked(src, raw, lang, dur, warn, chunk=60.0):
    """auto-editor 31.10 的苹果识别对某些声音会整条崩溃（SIGTRAP，换内容就好；2026-12 播客实测）：
    在静音处切成约 chunk 秒一段分别认，某段崩了换静音门槛重试、再不行对半切；最后仍崩的段保留崩前认出的字并提醒。"""
    sil = silences(src, min_d=0.3)
    cuts, t = [0.0], chunk
    while t < dur - 10:
        near = [(a + b) / 2 for a, b in sil if abs((a + b) / 2 - t) < chunk / 3 and b < dur]
        cuts.append(min(near, key=lambda x: abs(x - t)) if near else t)
        t = cuts[-1] + chunk
    todo, out = [[a, b] for a, b in zip(cuts, cuts[1:] + [dur])], []
    while todo:
        a, b = todo.pop(0)
        part, best = raw + ".part.wav", []
        run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{a:.3f}", "-i", src, "-t", f"{b - a:.3f}", "-vn",
             "-ac", "1", "-ar", "48000", part])
        for th in ("0.04", "0.02", "0.03", "0.01"):
            os.path.exists(raw + ".part") and os.remove(raw + ".part")
            r = run(["auto-editor", "whisper", part, "apple"] + lang + ["--format", "json", "--split-words", "-t", th, "-o", raw + ".part"])
            got = oscompat.read_words(raw + ".part") if os.path.exists(raw + ".part") else []
            best = got if len(got) > len(best) or not r.returncode else best
            if not r.returncode:
                break
        if r.returncode and b - a > 20:
            todo[:0] = [[a, (a + b) / 2], [(a + b) / 2, b]]
            continue
        if r.returncode:
            warn.append(f"第 {a:.0f}–{b:.0f} 秒机器没听全（只认出一部分字），这一段请你重点听")
        out += [{**w, "start": w["start"] + a * 1000, "end": w["end"] + a * 1000} for w in best]
    [os.remove(f) for f in (raw + ".part", raw + ".part.wav") if os.path.exists(f)]
    with open(raw, "w", encoding="utf-8") as f:
        f.write("".join(json.dumps(w, ensure_ascii=False) + "\n" for w in out))
    return subprocess.CompletedProcess([], 0, "", "")


# ---------- analyze ----------
def quiet_between(a, b, sil):
    return sum(max(0.0, min(b, y) - max(a, x)) for x, y in (sil or []))


def phrases_from(words, sil=None):
    """sil：原片实测静音区间。识别给的字时间常把静音吞掉（字与字首尾相接），判断「啊」「额」后面停没停要看它。"""
    ph, cur = [], []
    for w in words:
        if cur and (w["s"] - cur[-1]["e"] >= PHRASE_GAP or cur[-1].get("p", "")[:1] in PUNCT_END):
            ph.append(cur)
            cur = []
        cur.append(w)
    if cur:
        ph.append(cur)
    split = []
    for ws in ph:  # 句首单字语气词常被识别和后面连成一句，拆出来交给语气词规则
        first = ws[0]["t"]
        if len(ws) > 2 and not ws[0].get("p") and (
                first in LEAD_ALWAYS or (first in LEAD_IF_PAUSE and (
                    ws[1]["s"] - ws[0]["e"] >= 0.1 or quiet_between(ws[0]["s"], ws[1]["e"], sil) >= 0.12))):
            split += [ws[:1], ws[1:]]
        else:
            split.append(ws)
    out = []
    for k, ws in enumerate(split):
        text = "".join(w["t"] + w.get("p", "") for w in ws)
        prev_end = out[-1]["e"] if out else 0.0
        out.append({"id": f"p{k + 1:02d}", "text": text, "s": ws[0]["s"], "e": ws[-1]["e"],
                    "gap_before": round(ws[0]["s"] - prev_end, 3),
                    "slow": [w["t"] for w in ws if (w["e"] - w["s"]) / max(len(w["t"]), 1) > 0.45]})
    return out


def find_retakes(ph):
    """把可能是同一句的几遍聚成一簇，留最后一遍；把握不够的（相似度弱、开头同但说法不同、最后一遍偏短）标出来。"""
    clusters, used = [], set()
    for i in range(len(ph)):
        if i in used:
            continue
        members, sims, why = [i], [], []
        j = i
        while True:
            nxt = None
            for k in (j + 1, j + 2):
                if k >= len(ph) or k in used:
                    continue
                if k == j + 2 and (ph[j + 1]["e"] - ph[j + 1]["s"]) >= 0.6:
                    continue  # 中间夹的不是短语气词，不跨过去
                ok, s, reason = same_take(ph[j]["text"], ph[k]["text"])
                if ok:
                    nxt = (k, s, reason)
                    break
            if not nxt:
                break
            members.append(nxt[0])
            sims.append(nxt[1])
            why.append(nxt[2])
            j = nxt[0]
        if len(members) > 1:
            used.update(members)
            longest = max(len(norm(ph[m]["text"])) for m in members)
            flags = []
            if min(sims) < SIM_SURE:
                flags.append("开头一样但后面说法不同，可能是故意的排比，请你决定")
            last = norm(ph[members[-1]]["text"])
            if len(last) < longest * SHORT_LAST:
                flags.append("最后一遍明显偏短，可能只说了半截")
            else:
                for m in members[:-1]:
                    prev = norm(ph[m]["text"])
                    if len(prev) >= len(last) + 3 and prev.startswith(last):
                        flags.append(f"最后一遍比前面那遍少说了「{prev[len(last):]}」，请听一下要不要")
                        break
            clusters.append({"members": [ph[m]["id"] for m in members], "keep": ph[members[-1]]["id"],
                             "drop": [ph[m]["id"] for m in members[:-1]], "why": why,
                             "sure": not flags, "flags": flags})
    tails = []
    for a, b in zip(ph, ph[1:]):
        na, nb = norm(a["text"]), norm(b["text"])
        n = max((n for n in range(2, min(len(na), len(nb)) + 1) if na[-n:] == nb[:n]), default=0)
        if n:
            tails.append({"before": a["id"], "after": b["id"], "repeat": na[-n:]})
    return clusters, tails


def find_fillers(ph, trust_punct=True, keep_words=()):
    """默认删：词表里的语气词，和识别不成句的短声音（没标点，如把「呃」听成「饿了」）。
    带标点的短句（「对。」「第一，」）可能是有意义的话，只放进「请你决定」；序数词、应答词、学员保留词不碰。
    trust_punct=False（识别结果整体不出标点）时，没标点也不能当证据：短句一律只问。"""
    drop, ask = [], []
    for p in ph:
        t = norm(p["text"])
        short = len(t) <= FILLER_MAX_CHARS and p["e"] - p["s"] < FILLER_MAX_DUR
        if t in keep_words:
            continue
        if t in FILLERS:
            drop.append({"id": p["id"], "text": p["text"], "why": "单独的语气词"})
        elif t in KEEP_SHORT or not short:
            continue
        elif any(c in PUNCT_ALL for c in p["text"]) or not trust_punct:
            ask.append({"id": p["id"], "text": p["text"], "why": "单独成句的短话，可能有意义"})
        else:
            drop.append({"id": p["id"], "text": p["text"], "why": "一声短的嗯呃（识别成了字）"})
    return drop, ask


def plan_sha(ph):
    """分句结果的指纹：识别结果或分句规则一变，句子编号就变，旧决定必须作废。"""
    return hashlib.sha256(json.dumps([[p["id"], p["text"]] for p in ph], ensure_ascii=False).encode()).hexdigest()


def analyze(work):
    work = os.path.abspath(work)
    data = json.load(open(os.path.join(work, "words.json"), encoding="utf-8"))
    meta = data["meta"]
    sil = silences(meta["source"])
    ph = phrases_from(data["words"], sil)
    clusters, tails = find_retakes(ph)
    long_ph = [p for p in ph if len(norm(p["text"])) > 2]
    punct_ratio = sum(any(c in PUNCT_ALL for c in p["text"]) for p in long_ph) / max(len(long_ph), 1)
    trust = punct_ratio >= 0.3
    if not trust:
        meta["warnings"].append("识别结果大多没有标点，短句没法靠标点分辨是不是语气声：这一条的短句都只问不删")
    f_drop, f_ask = find_fillers(ph, trust, set(load_prefs().get("keep_words", [])))
    quiet_ratio = sum(min(y, meta["duration"]) - x for x, y in sil) / max(meta["duration"], 0.1)
    if quiet_ratio < 0.03:
        meta["warnings"].append("整条几乎找不到安静的地方，可能录进了背景音乐或底噪很大：停顿判断会不准，建议走手机路线或只看候选")
    voiced = []
    for a, b in zip(ph, ph[1:]):
        v = voiced_len(a["e"], b["s"], sil)
        if v > VOICED_MIN:
            voiced.append({"before": b["id"], "at": round(a["e"], 2), "len": round(v, 2)})
    pauses = [{"before": p["id"], "gap": p["gap_before"]} for p in ph[1:] if p["gap_before"] > PAUSE_COURSE]
    cand = {"meta": meta, "phrases": ph, "retakes": clusters, "tail_repeats": tails, "fillers": f_drop,
            "short_lines": f_ask, "voiced_gaps": voiced, "long_pauses": pauses}
    json.dump(cand, open(os.path.join(work, "candidates.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    by_id = {p["id"]: p for p in ph}
    drop, ask = [], []
    for c in clusters:
        k = by_id[c["keep"]]
        kept = f"留最后一遍（{k['s']:.0f} 秒处「{k['text'][:12]}」）"
        for d in c["drop"]:
            item = {"id": d, "text": by_id[d]["text"], "type": "重说", "note": "；".join(c["flags"] + [kept])}
            (drop if c["sure"] else ask).append(item)
    have = {d["id"] for d in drop + ask}
    drop += [{"id": f["id"], "text": f["text"], "type": "语气词", "note": f["why"]} for f in f_drop if f["id"] not in have]
    ask += [{"id": f["id"], "text": f["text"], "type": "短句", "note": f["why"]} for f in f_ask if f["id"] not in have]
    dec_p = os.path.join(work, "decisions.json")
    wsha = plan_sha(ph)
    if os.path.exists(dec_p) and json.load(open(dec_p, encoding="utf-8")).get("plan_sha") != wsha:
        os.replace(dec_p, os.path.join(work, "decisions.stale.json"))  # 识别结果变了，旧决定作废
    if not os.path.exists(dec_p):  # 不覆盖同一份识别结果上的学员决定
        json.dump({"plan_sha": wsha, "drop": sorted(drop, key=lambda d: by_id[d["id"]]["s"]), "ask": ask,
                   "keep_pause": [], "hook": [], "mainline": "", "speed": 1.0},
                  open(dec_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(os.path.join(work, "candidates.md"), "w", encoding="utf-8") as f:
        f.write("# 候选（脚本找的；默认删的在 decisions.json 的 drop，拿不准的在 ask，默认不删）\n\n")
        for w in meta["warnings"]:
            f.write(f"- ⚠ {w}\n")
        f.write("\n## 全部短语\n| id | 起 | 止 | 前停顿 | 文字 |\n|---|---|---|---|---|\n")
        for p in ph:
            f.write(f"| {p['id']} | {p['s']:.2f} | {p['e']:.2f} | {p['gap_before']:.2f} | {p['text']} |\n")
        f.write(f"\n重说簇 {len(clusters)}（有把握 {sum(c['sure'] for c in clusters)}）、尾巴重说 {len(tails)}（只标出，不自动删）、"
                f"语气词 {len(f_drop)}、待定短句 {len(f_ask)}、有声音没认出字的空档 {len(voiced)}（不压）、超过 0.5 秒的停顿 {len(pauses)}\n")
        for t in tails:
            f.write(f"- 尾巴重说：{t['before']}→{t['after']}「{t['repeat']}」\n")
        for v in voiced:
            f.write(f"- 有声音没认出字：第 {v['at']} 秒后约 {v['len']} 秒\n")
    return cand


# ---------- 学员偏好（越用越准）----------
def prefs_path():
    root = os.environ.get("YIYA_WORKSPACE") or os.path.expanduser("~/yiya-workspace")
    return os.path.join(root, "cut-prefs.json")


def load_prefs():
    try:
        return json.load(open(prefs_path(), encoding="utf-8"))
    except (OSError, ValueError):
        return {"keep_words": []}


def undo(work, numbers):
    """学员说「第 N 条别删」：按最新报告的编号（时间顺序）从 drop 里拿掉；语气词、短句记进保留词表，下一条视频不再删。"""
    work = os.path.abspath(work)
    cand = json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8"))
    dec_p = os.path.join(work, "decisions.json")
    dec = json.load(open(dec_p, encoding="utf-8"))
    by_id = {p["id"]: p for p in cand["phrases"]}
    as_items = lambda ds: sorted([d if isinstance(d, dict) else {"id": d} for d in ds], key=lambda d: by_id[d["id"]]["s"])
    # 编号按学员看到的那份报告（最新一版出片时的决定）来数；连说两次「第 N 条别删」中间没重新出片也不会错位
    snap_p, last = None, next_version(work) - 1
    if last >= 1 and os.path.exists(os.path.join(work, f"decisions_v{last}.json")):
        snap_p = os.path.join(work, f"decisions_v{last}.json")
    shown = as_items(json.load(open(snap_p, encoding="utf-8")).get("drop", []) if snap_p else dec.get("drop", []))
    bad = [n for n in numbers if not 1 <= n <= len(shown)]
    if bad:
        die(f"没有第 {bad[0]} 条（这一版一共 {len(shown)} 条）", "不知道要恢复哪一条", "按最新一版报告里的编号说")
    back = [shown[n - 1] for n in numbers]
    gone = {d["id"] for d in back}
    dec["drop"] = [d for d in as_items(dec.get("drop", [])) if d["id"] not in gone]
    dec["keep_repeats"] = sorted(set(dec.get("keep_repeats", [])) | {d["id"] for d in back if d.get("type") == "重说"})
    json.dump(dec, open(dec_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    prefs, learned = load_prefs(), []
    for d in back:
        t = norm(by_id[d["id"]]["text"])
        if d.get("type") in ("语气词", "短句") and len(t) <= 4 and t not in prefs["keep_words"]:
            prefs["keep_words"].append(t)
            learned.append(t)
    if learned:
        os.makedirs(os.path.dirname(prefs_path()), exist_ok=True)
        json.dump(prefs, open(prefs_path(), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    res = {"restored": [by_id[d["id"]]["text"] for d in back], "learned_keep_words": learned, "prefs": prefs_path()}
    print(json.dumps(res, ensure_ascii=False))
    return res


# ---------- render ----------
def next_version(work):
    return 1 + max([int(m.group(1)) for f in os.listdir(work) for m in [re.match(r"cut_v(\d+)\.", f)] if m] or [0])  # 最大号＋1：删了旧版也不重号


def inside(ph, rngs, edge=0.35):
    """整句（前后再各留 edge 秒）都落在同一个保留区间里的句子：声音原样拷贝，剪辑吃不掉它；回查时这类句子听写不一样只算识别前后不一致（真人素材常见），不当「该留的不见了」。"""
    return {p["id"] for p in ph if any(a <= p["s"] - edge and p["e"] + edge <= b for a, b in rngs)}


def cut_file(work, n):
    return next((os.path.join(work, f"cut_v{n}.{x}") for x in EXTS if os.path.exists(os.path.join(work, f"cut_v{n}.{x}"))), None)


def snap(rngs, sil, ph=(), lead=LEAD, tail=TAIL):
    """段尾落在静音里就收到静音开始后 tail 秒，段首同理；只往里收，不往外放。段尾不收进段里最后一句的字（ph，留 WORD_PAD）；
    段首不设此限：识别的字头时间普遍偏早（合成样片实测早 0.1–0.2 秒），按它限会把开口前的停顿留长，段首靠剪点对字检查兜底。"""
    out = []
    for s, e in rngs:
        e_min = max([p["e"] + WORD_PAD for p in ph if s - 0.01 <= p["s"] and p["e"] <= e + 0.01] + [s])
        for a, b in sil:
            if a < e <= b + 0.01 and a > s:
                e = min(e, max(a + tail, e_min))
            if a - 0.01 <= s < b and b < e:
                s = max(s, b - lead)
        out.append([round(s, 3), round(e, 3)])
    return out


def ranges_for(ph, drop, keep_pause, dur, hook=(), voiced=()):
    """要保留的区间。边距不越过相邻句（防止把被删内容带回来）；有声音没认出字的空档不压。"""
    hook = list(hook or [])
    idx = {p["id"]: i for i, p in enumerate(ph)}
    for h in hook:
        if h not in idx:
            die(f"钩子里的句子 {h} 不存在", "没法把钩子挪到开头", "重新跑 analyze 后，用新的句子编号写 hook")
    hi = sorted(idx[h] for h in hook)
    if hi and hi != list(range(hi[0], hi[-1] + 1)):
        die("钩子选的几句不是连着的", "挪到开头会拼错", "钩子只选连在一起的一句或几句")
    hold = set(keep_pause) | set(voiced)

    def bounds(i):
        p = ph[i]
        lo = ph[i - 1]["e"] if i > 0 else 0.0
        hi_ = ph[i + 1]["s"] if i + 1 < len(ph) else dur
        return max(lo, p["s"] - LEAD, 0.0), min(hi_, p["e"] + TAIL, dur)

    rngs, last = [], None
    for i, p in enumerate(ph):
        if p["id"] in drop or p["id"] in hook:
            continue
        s, e = bounds(i)
        if last is not None and last == i - 1 and (p["gap_before"] <= PAUSE_TARGET + 0.05 or p["id"] in hold):
            rngs[-1][1] = e  # 自然停顿、学员要留的停顿、有声音没认出字的空档：原样连着
        elif p["id"] in voiced and i > 0:
            rngs.append([ph[i - 1]["e"], e])  # 前一句删了，但空档里有没认出的声音，留着请学员听
        else:
            rngs.append([s, e])
        last = i
    for a, b in zip(rngs, rngs[1:]):
        if b[0] < a[1] - 1e-6:
            die("算出来的两段重叠了", "成片会把同一句播两遍", "把 candidates.json 和 decisions.json 发给我")
    if hi:
        s = max(ph[hi[0]]["s"] - LEAD, ph[hi[0] - 1]["e"] if hi[0] > 0 else 0.0, 0.0)
        nxt = ph[hi[-1] + 1]["s"] - 0.02 if hi[-1] + 1 < len(ph) else dur
        rngs.insert(0, [s, min(ph[hi[-1]]["e"] + TAIL, nxt)])
    return [[round(a, 3), round(b, 3)] for a, b in rngs]


def frame_align(rngs, fps):
    """起止都对齐到整帧，段与段不重叠（画面按帧切，声音跟着同一个边界走，拼多了也不累积错位）。"""
    out = []
    for s, e in rngs:
        fs, fe = int(round(s * fps)), int(round(e * fps))
        if out and out[-1][0] < fs < out[-1][1]:
            fs = out[-1][1]
        if fe > fs:
            out.append([fs, fe])
    return [[x / fps, y / fps] for x, y in out]


def label_seg(seg, text, vopt, aopt, ff):
    """用 auto-editor 自带的 libass 在画面顶部写字（本机 ffmpeg 可能没有 drawtext）；失败就留原段，不影响出片。"""
    tmp = seg + ".label.mkv"
    t = text.replace("\\", "\\\\").replace(":", "\\:").replace(",", "\\,")
    font = next((f for f in ("/System/Library/Fonts/Hiragino Sans GB.ttc", "/System/Library/Fonts/PingFang.ttc",
                             "/System/Library/Fonts/STHeiti Medium.ttc", r"C:\Windows\Fonts\msyh.ttc",
                             r"C:\Windows\Fonts\simhei.ttf") if os.path.exists(f)), None)  # 后两个：Windows 微软雅黑、黑体
    fo = f":font={oscompat.filter_path(font)}" if font else ""
    r = run(["auto-editor", seg, "--edit", "1", "--when-active", f"text:{t}:size=6:align=top:bg=#000000aa{fo}",
             "-o", tmp, "--no-open", "--progress", "none"])
    if r.returncode or not os.path.exists(tmp):
        return False
    fixed = seg + ".fixed.mkv"
    r = run(ff + ["-i", tmp] + vopt + aopt + [fixed])  # 统一编码参数，才能和其他段无损拼接
    if r.returncode:
        return False
    os.replace(fixed, seg)
    os.remove(tmp)
    return True


def ffmpeg_cut(src, rngs, out, has_video, speed=1.0, fps=30, gap=0.0, size=None, labels=None):
    """每段单独精确截出（画面整数帧、首尾 30ms 淡入淡出防爆音），中间段用无损 PCM 声音存成 mkv、无损拼接，
    最后只编一次 AAC（逐段编 AAC 再拼，每段的编码补位会让声音整体提前约 21 毫秒）；gap>0 时段与段之间插黑场。"""
    out = os.path.abspath(out)
    tmp = out + ".parts"
    os.makedirs(tmp, exist_ok=True)
    ff = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    vopt = (["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-crf", "18", "-r", str(fps)]
            if has_video else ["-vn"])
    aopt = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    popt = ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]  # 中间段：无损声音
    listing = []

    def add(p):
        listing.append("file '" + oscompat.list_path(p).replace("'", "'\\''") + "'")
    try:
        sep = None
        if gap > 0:
            sep = os.path.join(tmp, "gap.mkv")
            ins = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            if has_video:
                ins = ["-f", "lavfi", "-i", f"color=c=black:s={size[0]}x{size[1]}:r={fps}"] + ins
            r = run(ff + ins + ["-t", f"{gap}"] + vopt + popt + [sep])
            if r.returncode:
                sep = None
        for i, (s, e) in enumerate(rngs):
            d = e - s
            seg = os.path.join(tmp, f"{i:04d}.mkv")
            af = (f"afade=t=in:d={FADE},afade=t=out:st={max(0.0, d - FADE):.3f}:d={FADE},aresample=48000,"
                  f"apad=whole_dur={d:.4f},atrim=0:{d:.4f}")  # 声音补齐或截到和画面一样长
            nf = ["-frames:v", str(max(1, int(round(d * fps))))] if has_video else []
            r = run(ff + ["-ss", f"{s:.4f}", "-i", src, "-t", f"{d:.4f}", "-af", af] + nf + vopt + popt + [seg])
            if r.returncode:
                die(f"截第 {i + 1} 段失败：{r.stderr.strip()[-160:]}", "这一版没剪出来，原片没动", "换成 mp4 格式的原片再试，或把报错发给我")
            if labels and has_video and i < len(labels) and not label_seg(seg, labels[i], vopt, popt, ff):
                LABEL_FAILS.append(i + 1)
            if sep and i:
                add(sep)
            add(seg)
        lst = os.path.join(tmp, "list.txt")
        open(lst, "w", encoding="utf-8").write("\n".join(listing) + "\n")
        joined = os.path.join(tmp, "joined.mkv")
        r = run(ff + ["-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", joined])
        if r.returncode:
            die(f"拼接失败：{r.stderr.strip()[-160:]}", "这一版没剪出来，原片没动", "把报错发给我")
        if speed == 1.0:
            vcopy = ["-c:v", "copy"] if has_video else ["-vn"]
            r = run(ff + ["-i", joined] + vcopy + aopt + ["-movflags", "+faststart", out])
            if r.returncode:
                die(f"合成成片失败：{r.stderr.strip()[-160:]}", "这一版没剪出来，原片没动", "把报错发给我")
        else:
            filt = (["-filter_complex", f"[0:v]setpts=PTS/{speed}[v];[0:a]atempo={speed}[a]", "-map", "[v]", "-map", "[a]"]
                    if has_video else ["-af", f"atempo={speed}"])
            r = run(ff + ["-i", joined] + filt + vopt + aopt + [out])
            if r.returncode:
                die(f"变速失败：{r.stderr.strip()[-160:]}", "这一版没剪出来，原片没动", "先不变速（speed 设 1.0）出一版")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def render(work, speed=None, audio_format=None):
    work = os.path.abspath(work)
    LABEL_FAILS.clear()
    cand = json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8"))
    dec = json.load(open(os.path.join(work, "decisions.json"), encoding="utf-8"))
    meta, ph = cand["meta"], cand["phrases"]
    by_id = {p["id"]: p for p in ph}
    src = meta["source"]
    if sha(src) != meta["sha256"]:
        die("原片和识别时不是同一个文件了", "按旧的时间去剪会剪错位置", "重新跑 transcribe 和 analyze，再重新确认要删哪些")
    if dec.get("plan_sha") != plan_sha(ph):
        die("识别结果和这份剪辑决定对不上", "句子编号变了，照旧决定会删错句", "重新跑 analyze，按新的候选重新确认")
    items = []
    for d in dec.get("drop", []):
        d = d if isinstance(d, dict) else {"id": d}
        p = by_id.get(d["id"])
        if not p or (d.get("text") and norm(d["text"]) != norm(p["text"])):
            die(f"要删的「{d.get('text', d['id'])}」和识别结果对不上", "可能会删错句", "重新跑 analyze，按新的候选重新确认")
        items.append({"type": "删", "note": "", **d})
    items.sort(key=lambda d: by_id[d["id"]]["s"])  # 报告编号＝合集顺序＝原片时间顺序
    drop = {d["id"] for d in items}
    hook = dec.get("hook") or []
    hook = [hook] if isinstance(hook, str) else hook
    speed = float(speed or dec.get("speed") or 1.0)
    voiced = {v["before"] for v in cand.get("voiced_gaps", [])}
    rngs = ranges_for(ph, drop, set(dec.get("keep_pause", [])), meta["duration"], hook, voiced)
    rngs = snap(rngs, silences(src), ph)
    if not rngs:
        die("删到一句都不剩了", "出不了片", "检查 decisions.json 的 drop 是不是把所有句子都删了")
    info = probe(src)
    v = vstream(info)
    fps, size = (meta.get("fps") or fps_of(info)), ((v["width"], v["height"]) if v else None)
    if v:
        rngs = frame_align(rngs, fps)
    n = next_version(work)
    ext = "mp4" if v else (audio_format or "m4a")  # 纯音频进、音频出
    out = os.path.join(work, f"cut_v{n}.{ext}")
    json.dump({"ranges": rngs, "fps": fps, "speed": speed}, open(os.path.join(work, f"cut_v{n}.ranges.json"), "w"))
    json.dump(dec, open(os.path.join(work, f"decisions_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)  # 这一版按什么剪的，留档
    if os.path.abspath(out) == os.path.abspath(src):
        die("输出路径和原片相同", "会覆盖原片", "换一个工作目录")
    # 先验声、后出片：只渲声音 → 重新听写 → 该留的在不在、还有没有重说；不过关就不出画面
    proof_audio = os.path.join(work, f"proof_v{n}.m4a")
    if v:
        ffmpeg_cut(src, rngs, proof_audio, False, 1.0, fps)
    else:
        audio_cut(src, rngs, proof_audio)
    _, pw = transcribe(proof_audio, os.path.join(work, f"proof_v{n}"), meta.get("model", "apple"))
    proof = {"version": n, **scan(cand, drop | inside(ph, rngs) | set(dec.get("heard_ok", [])), pw, dec.get("keep_repeats", [])), "source_sha256": meta["sha256"], "plan_sha": dec.get("plan_sha"),
             "decisions_sha256": sha(os.path.join(work, "decisions.json")), "proof_audio_sha256": sha(proof_audio)}
    proof["length_diff"] = round(abs(float(probe(proof_audio)["format"]["duration"]) - sum(y - x for x, y in rngs)), 3)  # 兜底：区间里的内容整段都在
    proof["pass"] = proof["pass"] and proof["length_diff"] <= 0.1
    json.dump(proof, open(os.path.join(work, f"proof_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if not proof["pass"]:
        lines = [f"该留的这句听写里找不到：「{t}」" for t in proof["kept_but_missing"]] + \
                [f"还有重说：{' / '.join(g)}" for g in proof["leftover_retakes"]] + [f"试听长度和剪辑表差 {proof['length_diff']} 秒"] * (proof["length_diff"] > 0.1)
        die("先听了一遍要出的声音，没过：" + "；".join(lines), "这一版不出画面（省时间，也不会交出有问题的片）",
            "把这几句告诉学员，确认后改 decisions.json 再出片；proof_v" + str(n) + ".m4a 可以先听")
    if sha(os.path.join(work, "decisions.json")) != proof["decisions_sha256"] or sha(src) != meta["sha256"]:
        die("验声之后剪辑决定或原片又变了", "通行证作废", "重新跑 render")
    if v:
        ffmpeg_cut(src, rngs, out, True, speed, fps)
    else:
        audio_cut(src, rngs, out, speed)
    removed, at, t = [], [], 0.0
    for k, d in enumerate(items):
        p = by_id[d["id"]]
        s, e = max(0.0, p["s"] - 0.05), min(meta["duration"], p["e"] + 0.15)
        removed.append([s, e])
        at.append(t)
        t += e - s + REEL_GAP
    rem_out = os.path.join(work, f"removed_v{n}.{ext}")
    if removed and not v:
        audio_cut(src, removed, rem_out, gap=REEL_GAP)
    elif removed:
        labels = [f"第 {k} 条 · 原片 {int(by_id[d['id']]['s']) // 60}:{int(by_id[d['id']]['s']) % 60:02d}"
                  for k, d in enumerate(items, 1)]
        ffmpeg_cut(src, removed, rem_out, bool(v), 1.0, fps, gap=REEL_GAP, size=size, labels=labels)
    if sha(src) != meta["sha256"]:
        die("原片指纹变了", "原片可能被改动", "立刻停下，从备份恢复原片后告诉我")
    new_dur = float(probe(out)["format"]["duration"])

    def said(d):
        tx = by_id[d["id"]]["text"]
        if d.get("type") == "语气词" and norm(tx) not in FILLERS:
            return f"一声短的「嗯／呃」（字幕识别成了「{tx}」）"
        return tx
    rows = [f"| {k} | {d.get('type', '删')} | {said(d)} | 原片第 {by_id[d['id']]['s']:.0f} 秒 | 合集第 {a:.0f} 秒 | {d.get('note', '')} |"
            for k, (d, a) in enumerate(zip(items, at), 1)]
    vg = [x for x in cand.get("voiced_gaps", [])]
    hook_txt = "".join(by_id[h]["text"] for h in hook if h in by_id)
    with open(os.path.join(work, f"report_v{n}.md"), "w", encoding="utf-8") as f:
        f.write(f"# 粗剪报告 第 {n} 版\n\n- 原片：没动过（{os.path.basename(src)}）\n"
                f"- 时长：{meta['duration']:.0f} 秒 → {new_dur:.0f} 秒" + (f"（整体加快到 {speed} 倍）" if speed != 1.0 else "") + "\n"
                f"- 剪好的：{os.path.basename(out)}　　剪掉的部分合在一起：{os.path.basename(rem_out) + ('（每条顶上写着第几条、原片第几秒，条与条之间有一小段黑屏）' if v else '（按编号顺序，条与条之间空 0.4 秒）') if removed else '没有'}\n"
                f"- 开头钩子：{('把「' + hook_txt + '」提到了最前面') if hook_txt else '没有挪'}\n"
                f"- 停顿：原本不长的停顿都留着，长停顿压到约 {LEAD + TAIL:.1f} 秒，不会像机关枪\n"
                + "".join(f"- ⚠ 第 {x['at']:.0f} 秒后有约 {x['len']} 秒的声音没认出字，原样留着了，请听一下\n" for x in vg)
                + "".join(f"- ⚠ {w}\n" for w in meta.get("warnings", []))
                + (f"- ⚠ 「剪掉的部分」里第 {'、'.join(map(str, LABEL_FAILS))} 条没写上编号，按顺序数就行\n" if LABEL_FAILS else "")
                + "- 听审：人工听审未验证（你还没亲耳听过；听完告诉我「我听过了」）\n"
                "- 编号每一版都会重排，以这一版报告为准\n\n"
                "## 剪掉了什么（哪条不该剪，告诉我「第 N 条别删」，我出新的一版，这一版也留着）\n"
                "| # | 类型 | 原话 | 在原片 | 在「剪掉的部分」里 | 说明 |\n|---|---|---|---|---|---|\n" + "\n".join(rows) + "\n")
    print(json.dumps({"version": n, "cut": out, "removed": rem_out if removed else None, "before": meta["duration"],
                      "after": round(new_dur, 2), "segments": len(rngs)}, ensure_ascii=False))
    return n


# ---------- check ----------
def scan(cand, drop, words, keep_repeats=()):
    """听写回来的文字 vs 计划保留的句子：该留的在不在（按每句独有的用字判断，常见字组合不算数）、还有没有有把握的重说。
    keep_repeats：学员/模型明确要留的重复（句子 id），听写里出现它们的重复不算残留。"""
    allowed = [norm(p["text"]) for p in cand["phrases"] if p["id"] in set(keep_repeats)]
    ph = phrases_from(words)
    got = bigrams(norm("".join(p["text"] for p in ph)) or " ")
    kept = [p for p in cand["phrases"] if p["id"] not in drop and len(norm(p["text"])) > 2]
    missing = []
    for p in kept:
        own = bigrams(norm(p["text"])) - set().union(*[bigrams(norm(o["text"])) for o in kept if o is not p] or [set()])
        own = own or bigrams(norm(p["text"]))
        if len(own & got) / len(own) < 0.6:
            missing.append(p["text"])
    clusters, tails = find_retakes(ph)
    text_of = {x["id"]: x["text"] for x in ph}

    def intended(c):
        return allowed and all(any(similarity(text_of[m], a) >= 0.8 for a in allowed) for m in c["members"][:-1])
    sure = [c for c in clusters if c["sure"] and not intended(c)]
    return {"kept_but_missing": missing,
            "leftover_retakes": [[text_of[m] for m in c["members"]] for c in sure],
            "maybe_retakes": [[text_of[m] for m in c["members"]] for c in clusters if not c["sure"]],
            "intended_repeats": [[text_of[m] for m in c["members"]] for c in clusters if c["sure"] and intended(c)],
            "tail_repeats": tails, "pass": not missing and not sure}


def check(work, version=None):
    work = os.path.abspath(work)
    n = version or next_version(work) - 1
    out = cut_file(work, n)
    if not out:
        die(f"找不到第 {n} 版成片（cut_v{n}）", "没有成片可查", "先跑 render")
    cand = json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8"))
    dp = os.path.join(work, f"decisions_v{n}.json")  # 查哪一版就对哪一版的决定，撤销过也不对错账
    dec = json.load(open(dp if os.path.exists(dp) else os.path.join(work, "decisions.json"), encoding="utf-8"))
    drop = {d["id"] if isinstance(d, dict) else d for d in dec.get("drop", [])}
    _, words = transcribe(out, os.path.join(work, f"check_v{n}"), cand["meta"].get("model", "apple"))
    rp = os.path.join(work, f"cut_v{n}.ranges.json")
    safe = inside(cand["phrases"], json.load(open(rp))["ranges"]) if os.path.exists(rp) else set()
    res = {"version": n, **scan(cand, drop | safe | set(dec.get("heard_ok", [])), words, dec.get("keep_repeats", []))}
    info = probe(out)
    durs = {s["codec_type"]: float(s.get("duration") or 0) for s in info["streams"]}
    res["av_length_diff"] = round(abs(durs.get("video", durs.get("audio", 0)) - durs.get("audio", 0)), 3)
    if os.path.exists(rp) and "video" in durs:
        rr = json.load(open(rp))
        res["lip_sync"] = (sync_check(out, cand["meta"]["source"], rr["ranges"], rr["fps"]) if rr["speed"] == 1.0
                           else {"measurable": False, "note": "加速过的片子不做口型测量"})
    ls = res.get("lip_sync", {})
    res["pass"] = res["pass"] and res["av_length_diff"] <= 0.1 and ls.get("pass", True)
    json.dump(res, open(os.path.join(work, f"check_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False))
    return res


def main():
    oscompat.ensure_utf8(__file__)
    ap = argparse.ArgumentParser(description="一键粗剪口播")
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("transcribe"); a.add_argument("video"); a.add_argument("--out", required=True)
    a.add_argument("--model", default="apple")
    b = sp.add_parser("analyze"); b.add_argument("work")
    c = sp.add_parser("render"); c.add_argument("work"); c.add_argument("--speed", type=float)
    c.add_argument("--audio-format", choices=["m4a", "wav", "mp3"], help="纯音频输入时成片格式，默认 m4a")
    d = sp.add_parser("check"); d.add_argument("work"); d.add_argument("--version", type=int)
    u = sp.add_parser("undo"); u.add_argument("work"); u.add_argument("numbers", type=int, nargs="+")
    ar = ap.parse_args()
    if ar.cmd == "transcribe":
        meta, words = transcribe(ar.video, ar.out, ar.model)
        print(json.dumps({"words": len(words), "duration": meta["duration"], "warnings": meta["warnings"]}, ensure_ascii=False))
    elif ar.cmd == "analyze":
        c = analyze(ar.work)
        print(json.dumps({"phrases": len(c["phrases"]), "retakes": len(c["retakes"]), "fillers": len(c["fillers"]),
                          "ask_short": len(c["short_lines"]), "voiced_gaps": len(c["voiced_gaps"]),
                          "warnings": c["meta"]["warnings"]}, ensure_ascii=False))
    elif ar.cmd == "render":
        render(ar.work, ar.speed, ar.audio_format)
    elif ar.cmd == "undo":
        undo(ar.work, ar.numbers)
    else:
        sys.exit(0 if check(ar.work, ar.version)["pass"] else 2)


if __name__ == "__main__":
    main()
