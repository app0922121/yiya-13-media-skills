#!/usr/bin/env python3
# 自动复制自 yiya-13-audio-cut/scripts/mixlib.py（正本），勿手改；改正本后跑 python3 -I tools/sync_shared.py
"""响度与三层声音混音（yiya-13-audio-cut 正本；副本由 tools/sync_shared.py 复制进 yiya-13-footage-edit，副本勿手改）。
只用 Python 标准库＋ffmpeg。接口（BUILD-BRIEF 共用接口）：
  measure(path) -> {"I": LUFS, "TP": dBTP, "LRA": LU, "thresh": LUFS}
  normalize(src, dst, target_i=-16.0, target_tp=-1.0) -> measure(dst) 结果＋mode/gain_db/warnings
  speech_ranges(words_or_silences, gap_merge=1.5) -> [[s, e], ...]
  duck_mix(voice, bgm, ranges, dst, under_db=BGM_UNDER_DB, gap_db=BGM_GAP_DB, attack=0.08, release=0.5, loop=True) -> {"under_measured_db": ..}
做法来源（只借思路，不含其代码）：⚪ 两遍 loudnorm＋预判会不会退回 dynamic 借 slhck/ffmpeg-normalize（MIT）；
「测一次＋固定增益＋限幅」借 joeseesun/subcast（AGPL，只学机制）；按说话区间画音量包络、只在最终混音上做响度借 Auphonic 多轨算法文档。
不用 sidechaincompress：实测压低深度跟着人声音量走（同一段 11 dB / 21 dB 都出现过），落不成课稿「BGM 是人声 20–30%」（L2384）。
"""
import array
import json
import math
import os
import re
import subprocess
import tempfile
import wave

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats"]
ENV_RATE = 1000      # 音量包络的采样率（每毫秒一个点，ffmpeg 再平滑插值到 48k）
GAIN_LIMIT = 20.0    # 固定增益最多 ±20 dB（借 subcast）；更安静的素材先重录或手动处理
LOSSY_MARGIN = 0.6   # 有损编码（m4a/mp3）会抬高真峰值，限幅目标再留 0.6 dB
PCM_MARGIN = 0.2     # 无损也留 0.2 dB：loudnorm 处理时的真峰值估计和成品实测差一点
# 三层声音的 BGM 音量（audio-cut、footage-edit 共用这一处，文档也只写这一组数）。
# 课稿 L2384背景音乐音量取主声音的 20%–30%按振幅换成分贝：20·log10(0.30) = -10.5 dB，20·log10(0.20) = -14.0 dB。
BGM_UNDER_DB = -12.0          # 说话时 BGM 比人声低 12 dB（25%，20·log10(0.25) = -12.04，取区间中点）
BGM_UNDER_OK = (10.5, 14.0)   # 验收：实测说话段 BGM 比人声低 10.5–14 dB（就是课稿 20%–30%），不在就差多少补多少
BGM_GAP_DB = -5.0             # 停顿 ≥1.5 秒的过渡处：比人声低 5 dB（L2387抬高一点，课稿没给数；⚪ 推断，需人耳确认）


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def _codec(dst):
    ext = dst.rsplit(".", 1)[-1].lower()
    return {"m4a": ["-c:a", "aac", "-b:a", "192k"], "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
            "wav": ["-c:a", "pcm_s16le"]}.get(ext, ["-c:a", "aac", "-b:a", "192k"]), ext in ("m4a", "mp3", "aac", "mp4")


def _loudnorm_json(path, af="", i=-16.0, tp=-1.0, lra=11.0):
    chain = (af + "," if af else "") + f"loudnorm=I={i}:TP={tp}:LRA={lra}:print_format=json"
    r = _run(FF + ["-i", path, "-vn", "-af", chain, "-f", "null", "-"])
    m = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr)
    if r.returncode or not m:
        raise RuntimeError(f"响度测量失败：{path}：{r.stderr.strip()[-200:]}")
    return json.loads(m[-1])


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return -99.0
    return v if math.isfinite(v) else -99.0


def measure(path, af=""):
    """整条的综合响度 I（LUFS，按 BS.1770 门限，安静处不计入）、真峰值 TP（dBTP）、响度范围 LRA（LU）。"""
    j = _loudnorm_json(path, af)
    return {"I": _f(j["input_i"]), "TP": _f(j["input_tp"]), "LRA": _f(j["input_lra"]), "thresh": _f(j["input_thresh"])}


def _render(src, dst, af):
    codec, _ = _codec(dst)
    r = _run(FF + ["-y", "-i", src, "-vn", "-af", af + ",aresample=48000"] + codec + [dst])
    if r.returncode:
        raise RuntimeError(f"写出失败：{dst}：{r.stderr.strip()[-200:]}")


def normalize(src, dst, target_i=-16.0, target_tp=-1.0, pre_af=""):
    """两遍响度。第一遍测量；预判线性（整体只加一个增益，声音动态不变）会不会被 loudnorm 悄悄退回动态模式：
    线性增益后的真峰值超过目标就会退回（ffmpeg-normalize 同样判据）。不会退回 → 两遍 linear；
    会退回 → 改「测一次＋固定增益＋过采样限幅」，再实测一次、差多少补多少（最多补一次）。最后实测成品并返回。
    pre_af：响度前先做的滤镜（如轻压缩），测量和处理都包含它。"""
    _, lossy = _codec(dst)
    margin = LOSSY_MARGIN if lossy else PCM_MARGIN
    m = measure(src, pre_af)
    warnings, gain = [], target_i - m["I"]
    if abs(gain) > GAIN_LIMIT:
        warnings.append(f"原声太{'轻' if gain > 0 else '响'}，要调 {gain:.1f} dB，超过 ±{GAIN_LIMIT:.0f} dB 上限，只调了上限")
        gain = math.copysign(GAIN_LIMIT, gain)
    lra_t = max(7.0, min(20.0, m["LRA"] + 1.0))  # 目标范围放宽到原范围以上，不因 LRA 退回动态
    mode = "linear" if m["TP"] + gain <= target_tp - margin else "gain+limiter"
    pre = (pre_af + ",") if pre_af else ""
    if mode == "linear":
        j = _loudnorm_json(src, pre_af, target_i, target_tp - margin, lra_t)
        af = (f"{pre}loudnorm=I={target_i}:TP={target_tp - margin}:LRA={lra_t}:measured_I={j['input_i']}:"
              f"measured_TP={j['input_tp']}:measured_LRA={j['input_lra']}:measured_thresh={j['input_thresh']}:"
              f"offset={j['target_offset']}:linear=true")
        _render(src, dst, af)
    else:
        ceil = 10 ** ((target_tp - margin - 0.3) / 20)
        for _ in range(2):
            af = (f"{pre}volume={gain:.2f}dB,aresample=192000,"
                  f"alimiter=limit={ceil:.4f}:level=disabled:attack=5:release=50,aresample=48000")
            _render(src, dst, af)
            got = measure(dst)
            if abs(got["I"] - target_i) <= 0.5 or abs(gain) >= GAIN_LIMIT:
                break
            gain = max(-GAIN_LIMIT, min(GAIN_LIMIT, gain + (target_i - got["I"])))
    out = measure(dst)
    if out["TP"] > target_tp:
        warnings.append(f"成品真峰值 {out['TP']:.1f} dBTP 高于目标 {target_tp}")
    if abs(out["I"] - target_i) > 1.0:
        warnings.append(f"成品响度 {out['I']:.1f} LUFS 离目标 {target_i} 超过 1 LU")
    return {**out, "mode": mode, "gain_db": round(gain, 2), "target_i": target_i, "target_tp": target_tp,
            "warnings": warnings}


def speech_ranges(words_or_silences, gap_merge=1.5):
    """说话区间。两种输入：
    - 逐字列表 [{"s": 秒, "e": 秒}, ...]（auto-cut 的 words.json；也认 start/end 毫秒字段）；
    - {"silences": [[起, 止], ...], "duration": 总长}（silencedetect 的静音区间，取补集）。
    间隔短于 gap_merge 秒的合并（呼吸、句间停顿不让 BGM 抬起来，课稿 L2387不说话的过渡段才抬）。"""
    x = words_or_silences
    if isinstance(x, dict):
        dur, cur, rngs = float(x["duration"]), 0.0, []
        for a, b in sorted(x.get("silences", [])):
            b = min(float(b), dur)
            if a > cur:
                rngs.append([cur, float(a)])
            cur = max(cur, b)
        if cur < dur:
            rngs.append([cur, dur])
    else:
        rngs = []
        for w in x:
            s, e = (w["s"], w["e"]) if "s" in w else (w["start"] / 1000, w["end"] / 1000)
            rngs.append([float(s), float(e)])
        rngs.sort()
    out = []
    for s, e in rngs:
        if e - s <= 0.02:
            continue
        if out and s - out[-1][1] < gap_merge:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([round(s, 3), round(e, 3)])
    return [[round(a, 3), round(b, 3)] for a, b in out]


def _duration(path):
    r = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path])
    return float(json.loads(r.stdout)["format"]["duration"])


def envelope(ranges, dur, low, attack=0.08, release=0.5, fade_in=0.5, fade_out=2.0, rate=ENV_RATE):
    """BGM 音量包络（0–1 的倍数）：说话区间里是 low，之前 attack 秒内压下去、之后 release 秒内抬回 1；
    开头 fade_in 秒淡入、结尾 fade_out 秒淡出（课稿 L2605「BGM 渐弱收尾」）。"""
    n = int(math.ceil(dur * rate)) + 1
    env = [1.0] * n
    for s, e in ranges:
        a0, s0, e0, r0 = int((s - attack) * rate), int(s * rate), int(e * rate), int((e + release) * rate)
        for k in range(max(0, a0), min(n, r0)):
            if k < s0:
                v = 1.0 - (1.0 - low) * (k - a0) / max(1, s0 - a0)
            elif k <= e0:
                v = low
            else:
                v = low + (1.0 - low) * (k - e0) / max(1, r0 - e0)
            env[k] = min(env[k], v)
    for k in range(min(n, int(fade_in * rate))):
        env[k] *= k / (fade_in * rate)
    fo = int(fade_out * rate)
    for k in range(max(0, n - fo), n):
        env[k] *= max(0.0, (n - 1 - k) / fo)
    return env


def _write_env(env, path, rate=ENV_RATE):
    """写成立体声（两声道相同）：单声道再让 ffmpeg 转立体声会按 -3 dB 分到两边，包络就整体低了 3 dB（实测踩过）。"""
    a = array.array("h", (int(round(max(0.0, min(1.0, v)) * 32767)) for v in env for _ in (0, 1)))
    with wave.open(path, "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(rate), w.writeframes(a.tobytes())


def momentary(path):
    """每 0.1 秒一个瞬时响度（ebur128 的 M 值，K 计权、400ms 窗），返回 [(秒, LUFS), ...]。
    一律先转成立体声再量（混音里人声也是两个声道都有），人声和 BGM 才在同一把尺子上。"""
    r = _run(FF + ["-i", path, "-vn", "-af", "aresample=48000,aformat=channel_layouts=stereo,"
                   "ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file=-",
                   "-f", "null", "-"])
    ts = [float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stdout)]
    ms = [float(x) for x in re.findall(r"lavfi\.r128\.M=(-?[\d.]+|-?inf)", r.stdout.replace("-inf", "-120"))]
    return list(zip(ts, ms))


def _avg_db(vals):
    vals = [v for v in vals if v > -70]
    return 10 * math.log10(sum(10 ** (v / 10) for v in vals) / len(vals)) if vals else None


def speech_level(mv, ranges):
    """说话区间里人声的平均响度（瞬时响度的 400ms 窗整个落在区间内的那些点，按能量平均）。"""
    return _avg_db([m for t, m in mv if any(s + 0.4 <= t <= e for s, e in ranges)])


def level_gap(voice, bgm, ranges, attack=0.08, release=0.5, gap_merge=1.5):
    """实测：说话区间里（瞬时响度的 400ms 窗整个落在区间内）BGM 比人声低多少 dB（按 K 计权瞬时响度的能量平均）；
    逐段算出每段的差，给中位数和最差一段；再测过渡处（≥gap_merge 秒的空档）BGM 比说话时的人声低多少。"""
    mv, mb = momentary(voice), momentary(bgm)
    bt = dict((round(t, 1), m) for t, m in mb)
    per, sv, sb, gb = [], [], [], []
    for s, e in ranges:
        idx = [(m, bt.get(round(t, 1), -120)) for t, m in mv if s + 0.4 <= t <= e]  # M 的 400ms 窗以 t 结束
        v, b = _avg_db([x for x, _ in idx]), _avg_db([y for _, y in idx])
        if v is not None and b is not None:
            per.append(round(v - b, 1))
        sv += [x for x, _ in idx]
        sb += [y for _, y in idx]
    for (s0, e0), (s1, e1) in zip(ranges, ranges[1:]):
        if s1 - e0 >= gap_merge:
            gb += [m for t, m in mb if e0 + release + 0.4 <= t <= s1 - attack]
    v, b, g = _avg_db(sv), _avg_db(sb), _avg_db(gb)
    per.sort()
    return {"under_measured_db": round(v - b, 1) if v is not None and b is not None else None,
            "per_range_median_db": per[len(per) // 2] if per else None, "per_range_worst_db": per[0] if per else None,
            "ranges_measured": len(per),
            "gap_measured_db": round(v - g, 1) if v is not None and g is not None else None}


def duck_mix(voice, bgm, ranges, dst, under_db=BGM_UNDER_DB, gap_db=BGM_GAP_DB, attack=0.08, release=0.5, loop=True):
    """三层声音里的前两层：人声＋BGM。BGM 先按两者实测响度定基准（过渡时比人声低 |gap_db|），
    再乘按说话区间画的包络（说话时比人声低 |under_db|，压下 attack 秒、抬起 release 秒）。
    dst 写混好的人声＋BGM（未做最终响度，调用方再 normalize）；同目录另存 <dst>.bgm.wav 便于回听和实测。
    返回实测说话段 BGM 比人声低多少 dB（under_measured_db，正数＝低多少）等。"""
    dur = _duration(voice)
    iv, ib = speech_level(momentary(voice), ranges), _avg_db([m for _, m in momentary(bgm)])
    if iv is None:
        raise RuntimeError("没找到说话的地方，没法按说话区间压 BGM")
    if ib is None or ib < -60:
        raise RuntimeError("这段音乐几乎没有声音，没法当 BGM")
    g_gap = iv + gap_db - ib
    low = 10 ** ((under_db - gap_db) / 20)
    env = envelope(ranges, dur, low, attack, release)
    tmp = tempfile.mkdtemp()
    env_p = os.path.join(tmp, "env.wav")
    _write_env(env, env_p)
    bgm_track = dst + ".bgm.wav"
    loop_in = ["-stream_loop", "-1"] if loop else []
    fc = (f"[0:a]aresample=48000,aformat=channel_layouts=stereo,volume={g_gap:.2f}dB,apad,atrim=0:{dur:.3f}[b];"
          f"[1:a]aresample=48000[e];[b][e]amultiply[o]")
    r = _run(FF + ["-y"] + loop_in + ["-i", bgm, "-i", env_p, "-filter_complex", fc, "-map", "[o]",
                                       "-c:a", "pcm_f32le", bgm_track])
    if r.returncode:
        raise RuntimeError(f"BGM 包络处理失败：{r.stderr.strip()[-200:]}")
    fc = ("[0:a]aresample=48000,aformat=channel_layouts=stereo[v];[1:a]aresample=48000[b];"
          "[v][b]amix=inputs=2:normalize=0:duration=first[o]")
    r = _run(FF + ["-y", "-i", voice, "-i", bgm_track, "-filter_complex", fc, "-map", "[o]", "-c:a", "pcm_f32le", dst])
    if r.returncode:
        raise RuntimeError(f"混音失败：{r.stderr.strip()[-200:]}")
    os.remove(env_p)
    os.rmdir(tmp)
    res = level_gap(voice, bgm_track, ranges, attack, release)
    res.update({"voice_speech_lufs": round(iv, 1), "bgm_lufs_raw": round(ib, 1), "bgm_gain_db": round(g_gap, 2), "under_db_target": under_db,
                "gap_db_target": gap_db, "bgm_track": bgm_track, "ranges": len(ranges)})
    return res
