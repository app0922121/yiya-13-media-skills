#!/usr/bin/env python3
"""纯音频「句中按字删」（yiya-13-audio-cut 专用；auto-cut 的视频路线不用它——视频按字切会对不上口型）。

auto-cut 引擎按「短语」删：一句 10–15 秒的长句里夹着的「呃」「这个这个」它动不了。纯音频没有口型问题，可以按字删：
  默认删 ① 句中独立的纯语气声 嗯／呃／额／唔（实测发声 < 0.6 秒）；「啊」只在前后都有停顿时才删；
         ② 紧挨着的叠词口吃：同一个 1–3 字词立刻重复（这个这个→这个、非非同凡→非同凡），删前一遍；
  不删 单独出现的 这个／那个／就是／对吧／然后（常有意义）：只列进报告请学员听。

剪点：苹果识别的字级时间会漂 100–300 毫秒（2026-12 评测实测），直接按它切会吃字。做法分两步：
  1. 10 毫秒能量包络 → 切成「发声块」（高于底噪 14 dB 的连续段，再在 ≥6 dB 的谷底处分开）；
     要删的字和前后各两个字按时间顺序对到发声块上（允许识别时间漂），要删的字必须独占发声块，否则不删、改成「请你听」；
  2. 剪点＝发声块边缘 ±150 毫秒内（不越过相邻发声块）能量最低的那一帧；拼接用 avsync.audio_cut 的 15 毫秒等功率交叉淡化。
验证：剪后整条重新识别——还剩的独立语气声映射回原时间再补一刀（最多 2 轮）；每一刀再查两样：
  ① 剪掉的那一小段单独识别，认出语气声／本该删的字以外的字（例如「说」）＝刀下错了；
  ② 剪点前后各 1 秒，剪前、剪后各识别（单截一次、整条一次），两种都少了 ≥2 个字＝吃字。
任何一样不过就撤回这一刀，改成「请你听」。
每一个剪点（句级压停顿、删整句，和字级剪口，2026-12-04 专业审：句级剪点吃掉过「视频」）再做一遍「对字」（joint_checks）：
  剪点两边各 1 秒内计划保留的字（原声识别，删掉的整句不算）vs 剪后同一处（整条识别、单截识别各一次），两种都少 ≥2 个字＝吃字；
  句级剪点吃字 → 这一处不往静音里收、按原边界再出一遍；字级 → 撤回这一刀。修一轮还吃字就不出成品，告诉学员是哪几处。
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import autocut  # noqa: E402  （副本，正本在 yiya-13-auto-cut；只调用，不改）
from avsync import audio_cut, window_rms  # noqa: E402

FILLER = set("嗯呃额唔")
AH = "啊"
FILLER_MAX = 0.6          # 实测发声超过 0.6 秒的不当语气声（可能是拖长的字）
E_WORDS = {"额外", "额度", "额头", "额定", "金额", "名额", "数额", "限额", "份额", "差额", "余额", "总额", "超额", "巨额", "面额", "税额", "配额"}
LISTEN = ("这个", "那个", "就是", "对吧", "然后")
REDUP_OK = set("等讲往常谢看刚慢天人家年渐偏仅稍时处多说聊听想试走问找玩写读练学歇坐动摸算比哈呵嘻嘿哥姐妹弟爸妈奶爷宝星匆悄轻好早满高大小快白红静稳紧久远深默层步个一次条件样位句声点")
ABAB_OK = {"研究", "讨论", "考虑", "休息", "学习", "商量", "了解", "介绍", "收拾", "打扫", "锻炼", "活动", "体验", "尝试", "琢磨",
           "打听", "准备", "整理", "放松", "溜达", "交流", "沟通", "分析", "总结", "认识", "熟悉", "练习", "思考", "检查", "调整", "意思", "哈哈", "嘿嘿"}
WIN = 0.01                # 包络 10 毫秒一格
VOICE_DB = 14.0           # 高于底噪 14 dB 算在发声
DIP_DB = 6.0              # 发声段里比两边都低 6 dB 的谷底，当成字与字的分界
SHARE = 0.08             # 两个字挤在同一个发声块的罚分（秒）：块够多时一字一块
SNAP = 0.15               # 剪点离发声块边缘最多 150 毫秒
PAUSE_AH = 0.12           # 「啊」前后都要有 ≥0.12 秒的安静才删
LOST_MAX = 1              # 剪点前后 1 秒，剪后比剪前少 ≥2 个字＝吃字
JOINT_WIN = 1.0           # 对字检查：剪点两边各看 1 秒
ROUNDS = 3
CJK = re.compile(r"^[一-鿿]+$")


# ---------- 找候选（只看识别文字和停顿，纯函数）----------
def find(words):
    """words：words.json 的逐字列表（t/s/e/p）。返回 drop（默认删）和 listen（只列出请学员听）。
    drop 每条：kind 语气声|说重了，i/j＝要删的字的下标范围（含 j）。"""
    drop, listen, i, n = [], [], 0, len(words)
    taken = set()
    while i < n:
        w = words[i]
        t = w["t"]
        if t in FILLER and len(t) == 1:
            pair = (words[i - 1]["t"] + t if i else "", t + words[i + 1]["t"] if i + 1 < n else "")
            if t != "额" or not (pair[0][-2:] in E_WORDS or pair[1][:2] in E_WORDS):
                drop.append({"kind": "语气声", "i": i, "j": i})
                taken.add(i)
            i += 1
            continue
        if t == AH:
            drop.append({"kind": "语气声", "i": i, "j": i, "need_pause": True})
            taken.add(i)
            i += 1
            continue
        hit = None
        for L in (3, 2, 1):
            a, b = words[i:i + L], words[i + L:i + 2 * L]
            if len(b) < L:
                continue
            ta, tb = "".join(x["t"] for x in a), "".join(x["t"] for x in b)
            if ta != tb or not CJK.match(ta) or a[-1].get("p") or any(x.get("p") for x in a[:-1]):
                continue
            if (L == 1 and ta in REDUP_OK) or (L == 2 and (ta in ABAB_OK or ta[0] == ta[1] and ta[0] in REDUP_OK)):
                continue
            hit = L
            break
        if hit:
            drop.append({"kind": "说重了", "i": i, "j": i + hit - 1})
            taken.update(range(i, i + hit))
            i += hit
            continue
        i += 1
    for k in range(n - 1):
        two = words[k]["t"] + words[k + 1]["t"]
        if two in LISTEN and k not in taken and k + 1 not in taken:
            prev2 = "".join(x["t"] for x in words[max(0, k - 2):k])
            nxt2 = "".join(x["t"] for x in words[k + 2:k + 4])
            if prev2 != two and nxt2 != two:
                listen.append({"text": two, "s": words[k]["s"], "ctx": context(words, k, k + 1)})
    return drop, listen


def context(words, i, j, k=4):
    pre = "".join(x["t"] for x in words[max(0, i - k):i])
    mid = "".join(x["t"] for x in words[i:j + 1])
    post = "".join(x["t"] for x in words[j + 1:j + 1 + k])
    return f"{pre}〔{mid}〕{post}"


# ---------- 能量包络 → 发声块 ----------
def envelope(path):
    """每 10 毫秒一个 RMS（dBFS），3 格滑动平均。"""
    e = window_rms(path, WIN)
    return [sum(e[max(0, k - 1):k + 2]) / len(e[max(0, k - 1):k + 2]) for k in range(len(e))]


def floor_of(env):
    s = sorted(env)
    return s[int(len(s) * 0.10)] if s else -90.0


def units(env, a, b, floor):
    """[a, b] 秒内的发声块 [[起, 止], ...]（秒）。"""
    lo, hi = max(0, int(a / WIN)), min(len(env), int(b / WIN) + 1)
    thr = floor + VOICE_DB
    out, k = [], lo
    while k < hi:
        if env[k] <= thr:
            k += 1
            continue
        m = k
        while m < hi and env[m] > thr:
            m += 1
        out += split_dips(env, k, m)
        k = m
    return [[round(x * WIN, 2), round(y * WIN, 2)] for x, y in out]


def split_dips(env, s, e):
    """[s, e) 帧内按谷底切开：谷底比左右两侧最高点都低 DIP_DB。"""
    seg, cur = [], s
    for k in range(s + 2, e - 2):
        if env[k] <= env[k - 1] and env[k] <= env[k + 1] and env[k] < env[k - 2] and env[k] <= env[k + 2]:
            if k - cur < 4 or e - k < 4:
                continue
            left, right = max(env[cur:k]), max(env[k + 1:e])
            if left - env[k] >= DIP_DB and right - env[k] >= DIP_DB:
                seg.append([cur, k])
                cur = k + 1
    seg.append([cur, e])
    return seg


def _score(tok, u):
    a, b = tok["s"] - 0.1, tok["e"] + 0.1
    ov = max(0.0, min(b, u[1]) - max(a, u[0]))
    dist = max(0.0, u[0] - b, a - u[1])
    return ov - 0.25 * dist


def assign(toks, us, first, last):
    """把字按时间顺序对到发声块（可以几个字共用一块）；toks[first..last] 是要删的字，必须独占（和前后字不同块）。
    返回每个字的块下标，对不上返回 None。"""
    K, M = len(toks), len(us)
    if not M:
        return None
    NEG = -1e9
    best = [[NEG] * M for _ in range(K)]
    back = [[-1] * M for _ in range(K)]
    for u in range(M):
        best[0][u] = _score(toks[0], us[u])
    for k in range(1, K):
        strict = k == first or k == last + 1
        run = (NEG, -1)
        for u in range(M):
            if u >= 1 and best[k - 1][u - 1] > run[0]:
                run = (best[k - 1][u - 1], u - 1)
            cand = [run] + ([] if strict else [(best[k - 1][u] - SHARE, u)])
            v, frm = max(cand)
            if frm >= 0 and v > NEG / 2:
                best[k][u] = v + _score(toks[k], us[u])
                back[k][u] = frm
    u = max(range(M), key=lambda x: best[K - 1][x])
    if best[K - 1][u] <= NEG / 2:
        return None
    path = [u]
    for k in range(K - 1, 0, -1):
        u = back[k][u]
        path.append(u)
    path.reverse()
    if sum(_score(toks[k], us[path[k]]) for k in range(first, last + 1)) <= -0.05:
        return None  # 要删的字离它被分到的块太远：识别时间对不上声音
    return path


def lowest(env, a, b, prefer_late):
    """[a, b] 秒内能量最低的一帧（差 1.5 dB 以内算一样低，取靠近发声块的那头）。"""
    lo, hi = max(0, int(round(a / WIN))), min(len(env) - 1, int(round(b / WIN)))
    if hi < lo:
        return None
    m = min(env[lo:hi + 1])
    ks = [k for k in range(lo, hi + 1) if env[k] <= m + 1.5]
    return round((ks[-1] if prefer_late else ks[0]) * WIN + WIN / 2, 3)


def locate(words, i, j, env, floor, need_pause=False, kind="语气声"):
    """给 words[i..j] 找真实剪点。返回 {cs, ce, dur, shift_ms} 或 {"why": 不删的原因}。"""
    a0, b0 = max(0, i - 2), min(len(words), j + 3)
    toks = words[a0:b0]
    us = units(env, toks[0]["s"] - 0.35, toks[-1]["e"] + 0.35, floor)
    path = assign(toks, us, i - a0, j - a0)
    if path is None:
        return {"why": "和前后的字连成一片，找不到干净的下刀点，硬切会吃字"}
    ui, uj = path[i - a0], path[j - a0]
    on, off = us[ui][0], us[uj][1]
    prev_e = us[ui - 1][1] if ui > 0 else on - 0.5
    next_s = us[uj + 1][0] if uj + 1 < len(us) else off + 0.5
    if kind == "语气声" and off - on >= FILLER_MAX:
        return {"why": f"实测发声 {off - on:.2f} 秒，太长，可能不是语气声"}
    if need_pause and (on - prev_e < PAUSE_AH or next_s - off < PAUSE_AH):
        return {"why": "「啊」前后没有都停顿，多半是句尾语气，不删"}
    cs = lowest(env, max(prev_e, on - SNAP), on, True)
    ce = lowest(env, off, min(next_s, off + SNAP), False)
    if cs is None or ce is None or ce - cs < 0.06:
        return {"why": "找不到干净的下刀点"}
    shift = max(abs(on - words[i]["s"]), abs(off - words[j]["e"]))
    return {"cs": cs, "ce": ce, "dur": round(off - on, 2), "shift_ms": int(round(shift * 1000))}


def words_sha(words):
    return hashlib.sha256(json.dumps([[w["t"], w["s"]] for w in words], ensure_ascii=False).encode()).hexdigest()


def plan(work, src_audio):
    """clean 之后调用：把字级候选写进 decisions.json（word_drop / word_ask / word_listen）。不覆盖同一份识别上的学员决定。"""
    words = json.load(open(os.path.join(work, "words.json"), encoding="utf-8"))["words"]
    dec_p = os.path.join(work, "decisions.json")
    dec = json.load(open(dec_p, encoding="utf-8"))
    ws = words_sha(words)
    if dec.get("words_sha") == ws:
        return dec
    env = envelope(src_audio)
    fl = floor_of(env)
    raw, listen = find(words)
    tiny = [(p["s"], p["e"]) for p in json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8"))["phrases"]
            if len(autocut.norm(p["text"])) <= 2]  # 单独成句的「嗯」「对」归句级规则管（学员可能要留），字级不碰
    drop, ask = [], []
    for c in raw:
        if any(a - 0.01 <= words[c["i"]]["s"] <= b + 0.01 for a, b in tiny):
            continue
        loc = locate(words, c["i"], c["j"], env, fl, c.get("need_pause"), c["kind"])
        item = {"id": f"w{c['i']:04d}", "kind": c["kind"], "text": "".join(w["t"] for w in words[c["i"]:c["j"] + 1]),
                "ctx": context(words, c["i"], c["j"]), "s": words[c["i"]]["s"], **loc}
        if "why" not in loc:
            drop.append(item)
        elif not c.get("need_pause"):  # 「啊」不删是常态，不用请学员听
            ask.append(item)
    drop.sort(key=lambda x: x["s"])
    dec.update({"words_sha": ws, "word_drop": drop, "word_ask": ask, "word_listen": listen, "word_keep": dec.get("word_keep", [])})
    json.dump(dec, open(dec_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return dec


# ---------- 区间运算 ----------
def subtract(rngs, cuts):
    """保留区间减掉字级剪口；只减落在区间里面的（落在整句删除里的不算）。"""
    out = []
    for a, b in rngs:
        segs = [[a, b]]
        for c in sorted(cuts, key=lambda x: x["cs"]):
            nxt = []
            for s, e in segs:
                if c["cs"] >= e or c["ce"] <= s:
                    nxt.append([s, e])
                    continue
                if c["cs"] - s > 0.02:
                    nxt.append([s, c["cs"]])
                if e - c["ce"] > 0.02:
                    nxt.append([c["ce"], e])
            segs = nxt
        out += segs
    return [[round(s, 3), round(e, 3)] for s, e in out]


def applied(rngs, cuts):
    """真正生效的剪口（整个落在某个保留区间里的）。"""
    return [c for c in cuts if any(a < c["cs"] and c["ce"] < b for a, b in rngs)]


def to_src(t, rngs):
    """成品里第 t 秒 → 原声第几秒。"""
    acc = 0.0
    for a, b in rngs:
        if t <= acc + (b - a):
            return a + (t - acc)
        acc += b - a
    return rngs[-1][1] if rngs else t


def to_out(x, rngs):
    acc = 0.0
    for a, b in rngs:
        if a - 1e-6 <= x <= b + 1e-6:
            return acc + (x - a)
        acc += b - a
    return None


def lost_chars(before, after, removed=""):
    """剪前（去掉被删的字）有、剪后没有的字数。语气声不算。"""
    strip = lambda s: re.sub(r"[嗯呃额唔啊恩哦，。？！、\s,.?!]", "", s)
    b = strip(before)
    if removed and strip(removed) and strip(removed) in b:
        b = b.replace(strip(removed), "", 1)
    a = strip(after)
    m = difflib.SequenceMatcher(None, b, a, autojunk=False)
    return len(b) - sum(x.size for x in m.get_matching_blocks())


# ---------- 剪后验证 ----------
def _asr_text(path, work, tag, a, b, pad=0.0):
    """截 [a, b] 单独识别；pad>0 时前后各垫 pad 秒静音（很短的一小段不垫，识别器常常什么都不出）。"""
    snip = os.path.join(work, f"_snip_{tag}.wav")
    a = max(0.0, a)
    if pad > 0:
        autocut.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono:d={pad}",
                     "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", path, "-filter_complex",
                     "[1]aresample=48000,aformat=channel_layouts=mono[x];[0][x][0]concat=n=3:v=0:a=1", "-ac", "1", "-ar", "48000", snip])
    else:
        autocut.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{a:.3f}", "-i", path, "-t", f"{b - a:.3f}",
                     "-ac", "1", "-ar", "48000", snip])
    d = os.path.join(work, f"_snip_{tag}")
    try:
        _, ws = autocut.transcribe(snip, d)
        return "".join(w["t"] for w in ws)
    except SystemExit:
        return None
    finally:
        os.path.exists(snip) and os.remove(snip)
        shutil.rmtree(d, ignore_errors=True)


def extra_in_removed(heard, cut):
    """剪掉的那一小段单独识别：认出了语气声和本该删的字以外的字＝刀下得不对（实测假刀切在「说」上会认出「说」）。"""
    allowed = set(cut["text"]) | FILLER | set("啊恩哦")
    return "".join(c for c in re.sub(r"[，。？！、\s,.?!]", "", heard or "") if c not in allowed)


def window_text(words, a, b):
    return "".join(w["t"] for w in words if a <= (w["s"] + w["e"]) / 2 <= b)


def neighbor_check(src, proof, rngs, cut, work, src_words=None, proof_words=None):
    """剪点前后各 1 秒，两种比法都看：① 剪前、剪后各截 2 秒单独识别；② 整条识别里同一段（有上下文，更稳）。
    两种都少了 ≥2 个字才算吃字（单截 2 秒识别，开头结尾的字常认错，只看一种会误报）。"""
    t = to_out(cut["cs"] - 0.001, rngs)
    if t is None:
        return {"checked": False}
    rm = cut["text"] if cut["kind"] == "说重了" else ""
    before = _asr_text(src, work, "b", cut["cs"] - 1.0, cut["ce"] + 1.0)
    after = _asr_text(proof, work, "a", t - 1.0, t + 1.0)
    if before is None or after is None:
        return {"checked": False}
    lost = lost_chars(before, after, rm)
    heard = _asr_text(src, work, "r", cut["cs"], cut["ce"], pad=0.4) or ""
    extra = extra_in_removed(heard, cut)
    full = None
    if src_words is not None and proof_words is not None:
        fb = window_text(src_words, cut["cs"] - 1.0, cut["ce"] + 1.0)
        fa = window_text(proof_words, t - 1.2, t + 1.2)
        full = lost_chars(fb, fa, rm)
    ok = not extra and (lost <= LOST_MAX or (full is not None and full <= LOST_MAX))
    return {"checked": True, "before": before, "after": after, "lost": lost, "lost_full": full, "removed_heard": heard,
            "extra": extra, "ok": ok}


LATIN = re.compile(r"[A-Za-z0-9]+")


def _tok(s):
    """英文、数字一串算一个字（识别常把 webex 认成 Weat/Yeax，按字母数会误报吃字）。"""
    return LATIN.sub("#", s or "")


def joints(rngs, cuts):
    """成品里的每一个剪点：[{n, b, c, t, level, cut}]。b＝前一段在原声的结束，c＝后一段的开始，t＝成品里第几秒。"""
    out, t = [], 0.0
    for k in range(len(rngs) - 1):
        t += rngs[k][1] - rngs[k][0]
        b, c = rngs[k][1], rngs[k + 1][0]
        wc = next((x for x in cuts if abs(x["cs"] - b) < 0.005 and abs(x["ce"] - c) < 0.005), None)
        out.append({"n": k + 1, "b": b, "c": c, "t": round(t, 3), "level": "字" if wc else "句", "cut": wc})
    return out


def expected_text(j, rngs, k, src_words, ph, drop):
    """剪点两边各 1 秒内（不越过这两段）＋夹在中间的原声里，计划保留的字（删掉的整句不算）。"""
    gone = [(p["s"], p["e"]) for p in ph if p["id"] in drop]
    after_b = min([r[0] for r in rngs if r[0] >= j["b"] - 1e-6] + [float("inf")])
    before_c = max([r[1] for r in rngs if r[1] <= j["c"] + 1e-6] + [0.0])
    wins = [(max(j["b"] - JOINT_WIN, rngs[k][0]), after_b), (before_c, min(j["c"] + JOINT_WIN, rngs[k + 1][1]))]
    keep = [w for w in src_words if not any(a - 1e-6 <= w["s"] and w["e"] <= z + 1e-6 for a, z in gone)
            and any(a <= (w["s"] + w["e"]) / 2 <= z for a, z in wins)]
    return "".join(w["t"] for w in sorted({id(w): w for w in keep}.values(), key=lambda w: w["s"]))


def joint_checks(src_words, ph, drop, rngs, cuts, out_audio, out_words, work):
    """每一个剪点的对字检查。整条识别（out_words）和单截 2 秒识别各比一次，两种都少 ≥2 个字才算吃字（同 neighbor_check）。"""
    res = []
    for k, j in enumerate(joints(rngs, cuts)):
        exp = expected_text(j, rngs, k, src_words, ph, drop)
        rm = j["cut"]["text"] if j["cut"] else ""
        lo, hi = j["t"] - min(JOINT_WIN, rngs[k][1] - rngs[k][0]), j["t"] + min(JOINT_WIN, rngs[k + 1][1] - rngs[k + 1][0])
        full = window_text(out_words, lo - 0.2, hi + 0.2)
        snip = _asr_text(out_audio, work, "j", lo, hi)
        lf = lost_chars(_tok(exp), _tok(full), _tok(rm))
        ls = None if snip is None else lost_chars(_tok(exp), _tok(snip), _tok(rm))
        ok = lf <= LOST_MAX or (ls is not None and ls <= LOST_MAX)
        res.append({"n": j["n"], "level": j["level"], "src": [round(j["b"], 3), round(j["c"], 3)], "out": j["t"],
                    "expected": exp, "heard_full": full, "heard_snip": snip, "lost_full": lf, "lost_snip": ls, "ok": ok,
                    "cut_id": j["cut"]["id"] if j["cut"] else None})
    return res


def leftovers(pw, rngs, env, floor, known):
    """剪后识别里还剩的独立语气声：映射回原声时间，按同样规则定剪点（识别第一遍漏掉的）。"""
    found = []
    raw, _ = find(pw)
    for c in raw:
        if c["kind"] != "语气声" or c.get("need_pause"):
            continue
        toks = [{**w, "s": to_src(w["s"], rngs), "e": to_src(w["e"], rngs)} for w in pw]
        if any(abs(toks[c["i"]]["s"] - k) < 0.5 for k in known) or (
                (c["i"] == 0 or pw[c["i"] - 1].get("p")) and pw[c["i"]].get("p")):
            continue  # 已处理过的；自成一句的「嗯。」可能是回应，归句级规则管
        loc = locate(toks, c["i"], c["j"], env, floor)
        item = {"id": f"x{int(toks[c['i']]['s'] * 1000):07d}", "kind": "语气声", "text": pw[c["i"]]["t"],
                "ctx": context(pw, c["i"], c["j"]), "s": round(toks[c["i"]]["s"], 3), "late": True, **loc}
        found.append(item)
    return found


def count_fillers(words):
    return sum(1 for w in words if w["t"] in FILLER and len(w["t"]) == 1)


# ---------- 出片（纯音频；句级沿用 auto-cut 的规则和函数，字级在这里）----------
def _phrase_items(dec, by_id):
    items = []
    for d in dec.get("drop", []):
        d = d if isinstance(d, dict) else {"id": d}
        p = by_id.get(d["id"])
        if not p or (d.get("text") and autocut.norm(d["text"]) != autocut.norm(p["text"])):
            autocut.die(f"要删的「{d.get('text', d['id'])}」和识别结果对不上", "可能会删错句", "重新跑 clean，按新的候选重新确认")
        items.append({"type": d.get("type", "删"), "note": d.get("note", ""), **d, "s": p["s"], "e": p["e"], "level": "句"})
    return items


def merged(dec, by_id):
    """报告编号：句级删除和字级删除按原声时间合在一起排。"""
    keep = set(dec.get("word_keep", []))
    rows = _phrase_items(dec, by_id) + [{**c, "level": "字"} for c in dec.get("word_drop", []) if c["id"] not in keep]
    return sorted(rows, key=lambda d: d["s"])


def render(work, speed=None):
    work = os.path.abspath(work)
    cand = json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8"))
    dec_p = os.path.join(work, "decisions.json")
    dec = json.load(open(dec_p, encoding="utf-8"))
    meta, ph = cand["meta"], cand["phrases"]
    by_id = {p["id"]: p for p in ph}
    src = meta["source"]
    if autocut.sha(src) != meta["sha256"]:
        autocut.die("降噪后的声音和识别时不是同一个文件了", "按旧的时间去剪会剪错位置", "重新跑 clean")
    if dec.get("plan_sha") != autocut.plan_sha(ph):
        autocut.die("识别结果和这份剪辑决定对不上", "句子编号变了，照旧决定会删错句", "重新跑 clean，按新的候选重新确认")
    drop = {d["id"] for d in _phrase_items(dec, by_id)}
    hook = dec.get("hook") or []
    hook = [hook] if isinstance(hook, str) else hook
    speed = float(speed or dec.get("speed") or 1.0)
    voiced = {v["before"] for v in cand.get("voiced_gaps", [])}
    raw = autocut.ranges_for(ph, drop, set(dec.get("keep_pause", [])), meta["duration"], hook, voiced)
    base = autocut.snap(raw, autocut.silences(src), ph)  # 静音门槛按素材自适应；段尾不收进句子的字
    if not base:
        autocut.die("删到一句都不剩了", "出不了片", "检查 decisions.json 的 drop 是不是把所有句子都删了")
    env = envelope(src)
    fl = floor_of(env)
    src_words = json.load(open(os.path.join(work, "words.json"), encoding="utf-8"))["words"]
    n = autocut.next_version(work)
    proof_audio = os.path.join(work, f"proof_v{n}.m4a")
    verified, log = {}, []
    for rnd in range(ROUNDS):  # 剪 → 重新识别 → 补漏掉的语气声、撤回吃字的刀 → 再剪；没有变化就停
        keep = set(dec.get("word_keep", []))
        cuts = applied(base, [c for c in dec.get("word_drop", []) if c["id"] not in keep])
        rngs = subtract(base, cuts)
        audio_cut(src, rngs, proof_audio)
        _, pw = autocut.transcribe(proof_audio, os.path.join(work, f"proof_v{n}"), meta.get("model", "apple"))
        changed = False
        for c in cuts:
            key = (c["cs"], c["ce"])
            if key not in verified:
                verified[key] = neighbor_check(src, proof_audio, rngs, c, work, src_words, pw)
            v = verified[key]
            c["verify"] = v
            if v.get("checked") and not v["ok"]:
                dec["word_drop"] = [x for x in dec["word_drop"] if x["id"] != c["id"]]
                why = (f"剪掉的那一小段里听出了「{v['extra']}」" if v["extra"] else
                       f"剪后旁边少了 {v['lost']} 个字（剪前「{v['before']}」→ 剪后「{v['after']}」）")
                dec.setdefault("word_ask", []).append({**c, "why": f"剪后复听：{why}，怕吃字，先不删"})
                log.append(f"第 {rnd + 1} 轮撤回 {c['ctx']}")
                changed = True
        if rnd < ROUNDS - 1:
            known = [c["s"] for c in dec.get("word_drop", []) + dec.get("word_ask", [])]
            for x in leftovers(pw, rngs, env, fl, known):
                if "why" in x:
                    dec.setdefault("word_ask", []).append(x)
                else:
                    dec.setdefault("word_drop", []).append(x)
                    changed = True
                log.append(f"第 {rnd + 1} 轮剪后识别又发现 {x['ctx']}" + ("（补删）" if "why" not in x else f"（不删：{x['why']}）"))
        if not changed:
            break
        json.dump(dec, open(dec_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    proof_rngs, fixes = rngs, []
    for attempt in range(2):  # 每一个剪点对字；吃字的修一轮（句级：不往静音里收；字级：撤回这一刀），再查一遍
        keep = set(dec.get("word_keep", []))
        cuts = applied(base, [c for c in dec.get("word_drop", []) if c["id"] not in keep])
        rngs = subtract(base, cuts)
        if rngs != proof_rngs:
            audio_cut(src, rngs, proof_audio)
            _, pw = autocut.transcribe(proof_audio, os.path.join(work, f"proof_v{n}"), meta.get("model", "apple"))
            proof_rngs = rngs
        jres = joint_checks(src_words, ph, drop, rngs, cuts, proof_audio, pw, work)
        bad = [j for j in jres if not j["ok"]]
        if not bad or attempt:
            break
        for j in bad:
            fixes.append(f"剪点 {j['n']}（原声第 {j['src'][0]:.1f} 秒）剪后少了字：该有「{j['expected']}」，听到「{j['heard_full']}」→ "
                         + ("撤回这一刀" if j["level"] == "字" else "这一处不往静音里收，按原边界重出"))
            if j["level"] == "字":
                c = next(x for x in dec["word_drop"] if x["id"] == j["cut_id"])
                dec["word_drop"] = [x for x in dec["word_drop"] if x["id"] != c["id"]]
                dec.setdefault("word_ask", []).append({**c, "why": "剪后对字少了字，怕吃字，先不删"})
                continue
            for i, r in enumerate(base):
                if abs(r[1] - j["src"][0]) < 0.005:
                    r[1] = raw[i][1]
                if abs(r[0] - j["src"][1]) < 0.005:
                    r[0] = raw[i][0]
    for c in dec.get("word_drop", []):  # 校验结果写回决定文件，报告和撤销都看它
        v = verified.get((c.get("cs"), c.get("ce")))
        if v:
            c["verify"] = v
    json.dump(dec, open(dec_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump({"ranges": rngs, "fps": None, "speed": speed, "word_cuts": [c["id"] for c in cuts]}, open(os.path.join(work, f"cut_v{n}.ranges.json"), "w"))
    json.dump(dec, open(os.path.join(work, f"decisions_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    sc = autocut.scan(cand, drop | autocut.inside(ph, rngs) | set(dec.get("heard_ok", [])), pw, dec.get("keep_repeats", []))
    proof = {"version": n, **sc, "fillers_left": count_fillers(pw), "word_cuts": len(cuts), "rounds": log + fixes, "joints": jres,
             "source_sha256": meta["sha256"], "plan_sha": dec.get("plan_sha"),
             "decisions_sha256": autocut.sha(dec_p), "proof_audio_sha256": autocut.sha(proof_audio)}
    proof["length_diff"] = round(abs(float(autocut.probe(proof_audio)["format"]["duration"]) - sum(y - x for x, y in rngs)), 3)
    proof["pass"] = proof["pass"] and proof["length_diff"] <= 0.1 and all(j["ok"] for j in jres)
    json.dump(proof, open(os.path.join(work, f"proof_v{n}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if not proof["pass"]:
        lines = [f"该留的这句听写里找不到：「{t}」" for t in proof["kept_but_missing"]] + \
                [f"还有重说：{' / '.join(g)}" for g in proof["leftover_retakes"]] + [f"试听长度和剪辑表差 {proof['length_diff']} 秒"] * (proof["length_diff"] > 0.1) + \
                [f"第 {j['n']} 个剪点（原声第 {j['src'][0]:.0f} 秒）少了字：该有「{j['expected']}」，听到「{j['heard_full']}」" for j in jres if not j["ok"]]
        autocut.die("先听了一遍要出的声音，没过：" + "；".join(lines), "这一版不出成品",
                    f"把这几句告诉学员，确认后改 decisions.json 再出；proof_v{n}.m4a 可以先听")
    out = os.path.join(work, f"cut_v{n}.wav")
    audio_cut(src, rngs, out, speed)
    rows = merged(dec, by_id)
    rows = [r for r in rows if r["level"] == "句" or any(r["id"] == c["id"] for c in cuts)]
    removed, at, t = [], [], 0.0
    for r in rows:
        s, e = (max(0.0, r["s"] - 0.05), min(meta["duration"], r["e"] + 0.15)) if r["level"] == "句" else (r["cs"], r["ce"])
        removed.append([s, e])
        at.append(t)
        t += e - s + autocut.REEL_GAP
    rem_out = os.path.join(work, f"removed_v{n}.wav")
    if removed:
        audio_cut(src, removed, rem_out, gap=autocut.REEL_GAP)
    if autocut.sha(src) != meta["sha256"]:
        autocut.die("降噪后的声音指纹变了", "可能被改动", "重新跑 clean")
    new_dur = float(autocut.probe(out)["format"]["duration"])
    write_report(work, n, meta, rows, at, dec, proof, new_dur, speed, out, rem_out if removed else None)
    print(json.dumps({"version": n, "cut": out, "before": meta["duration"], "after": round(new_dur, 2), "segments": len(rngs),
                      "word_cuts": len(cuts), "fillers_left": proof["fillers_left"]}, ensure_ascii=False))
    return n


def write_report(work, n, meta, rows, at, dec, proof, new_dur, speed, out, rem):
    def said(r):
        if r["level"] == "字":
            return r["ctx"]
        if r.get("type") == "语气词" and autocut.norm(r["text"]) not in autocut.FILLERS:
            return f"一声短的「嗯／呃」（识别成了「{r['text']}」）"
        return r["text"]

    def note(r):
        if r["level"] == "句":
            return r.get("note", "")
        v = r.get("verify") or {}
        chk = f"剪后前后 1 秒重新识别：「{v['after']}」" if v.get("checked") else "剪后没能单独复核这一刀，请重点听"
        late = "剪后复听才发现；" if r.get("late") else ""
        return f"{late}剪点对到声音最低处（识别时间偏了 {r['shift_ms']} 毫秒）；{chk}"
    table = [f"| {k} | {r.get('type') if r['level'] == '句' else r['kind']} | {said(r)} | 原声第 {r['s']:.0f} 秒 | 合集第 {a:.0f} 秒 | {note(r)} |"
             for k, (r, a) in enumerate(zip(rows, at), 1)]
    asks = dec.get("word_ask", [])
    lis = dec.get("word_listen", [])
    js = proof.get("joints", [])
    vg = json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8")).get("voiced_gaps", [])
    with open(os.path.join(work, f"report_v{n}.md"), "w", encoding="utf-8") as f:
        f.write(f"# 音频剪辑报告 第 {n} 版\n\n- 原文件：没动过\n"
                f"- 时长：{meta['duration']:.0f} 秒 → {new_dur:.0f} 秒" + (f"（整体加快到 {speed} 倍）" if speed != 1.0 else "") + "\n"
                f"- 剪好的：{os.path.basename(out)}　　剪掉的部分合在一起：{os.path.basename(rem) + '（按编号顺序，条与条之间空 0.4 秒）' if rem else '没有'}\n"
                f"- 句子中间也按字删了：{sum(r['level'] == '字' for r in rows)} 处（语气声、说重了的字）；剪后整条重新识别，还剩独立的「呃／嗯」{proof['fillers_left']} 个\n"
                + f"- 每一个剪点都对过字：{len(js)} 个（压停顿、删整句 {sum(j['level'] == '句' for j in js)} 个，句中按字删 {sum(j['level'] == '字' for j in js)} 个），"
                f"剪点前后各 1 秒剪前剪后比字，{'全部没少字' if all(j['ok'] for j in js) else '有少字的，见文末'}（机器比的字，不等于你听过）\n"
                + "".join(f"- 复核记录：{x}\n" for x in proof["rounds"])
                + "".join(f"- ⚠ {w}\n" for w in meta.get("warnings", []))
                + "".join(f"- ⚠ 第 {x['at']:.0f} 秒后的停顿里有约 {x['len']} 秒声音没认出字，停顿原样留着没压，请听一下\n" for x in vg)
                + "- 听审：人工听审未验证（你还没亲耳听过；听完告诉我「我听过了」）\n- 编号每一版都会重排，以这一版报告为准\n\n"
                "## 剪掉了什么（哪条不该剪，告诉我「第 N 条别删」，我出新的一版，这一版也留着）\n"
                "| # | 类型 | 原话（〔〕里是删掉的） | 在原声 | 在「剪掉的部分」里 | 说明 |\n|---|---|---|---|---|---|\n" + "\n".join(table) + "\n")
        if asks:
            f.write("\n## 没删，请你听（想删告诉我）\n" + "".join(f"- 原声第 {a['s']:.0f} 秒 {a['ctx']}：{a['why']}\n" for a in asks))
        if lis:
            f.write(f"\n## 口头禅，常有意义，没删（{len(lis)} 处，听着多余就告诉我哪几处）\n"
                    + "".join(f"- 第 {x['s']:.0f} 秒 {x['ctx']}\n" for x in lis))
        if js:
            f.write("\n## 每个剪点的对字检查（剪点前后各 1 秒：该有的字 vs 剪后听到的字；少 ≥2 个字算吃字）\n"
                    "| 剪点 | 类型 | 在原声 | 在成品 | 该有的字 | 剪后听到 | 少几个字 | 结果 |\n|---|---|---|---|---|---|---|---|\n"
                    + "".join(f"| {j['n']} | {'压停顿/删整句' if j['level'] == '句' else '句中按字删'} | 第 {j['src'][0]:.1f} 秒 | 第 {j['out']:.1f} 秒 | "
                              f"{j['expected']} | {j['heard_full']} | {j['lost_full']}" + (f"（单截 {j['lost_snip']}）" if j["lost_snip"] is not None else "")
                              + f" | {'✅' if j['ok'] else '❌'} |\n" for j in js))


def undo(work, numbers):
    """「第 N 条别删」：按最新一版报告的合并编号。句级交给 autocut.undo（换成它自己的编号），字级记进 word_keep。"""
    work = os.path.abspath(work)
    cand = json.load(open(os.path.join(work, "candidates.json"), encoding="utf-8"))
    by_id = {p["id"]: p for p in cand["phrases"]}
    last = autocut.next_version(work) - 1
    snap_p = os.path.join(work, f"decisions_v{last}.json")
    shown_dec = json.load(open(snap_p if last >= 1 and os.path.exists(snap_p) else os.path.join(work, "decisions.json"), encoding="utf-8"))
    rows = merged(shown_dec, by_id)
    rp = os.path.join(work, f"cut_v{last}.ranges.json")
    if os.path.exists(rp):  # 报告里只列真正生效的字级剪口
        live = set(json.load(open(rp)).get("word_cuts", []))
        rows = [r for r in rows if r["level"] == "句" or r["id"] in live]
    bad = [k for k in numbers if not 1 <= k <= len(rows)]
    if bad:
        autocut.die(f"没有第 {bad[0]} 条（这一版一共 {len(rows)} 条）", "不知道要恢复哪一条", "按最新一版报告里的编号说")
    phr = [r for r in rows if r["level"] == "句"]
    p_nums = [phr.index(rows[k - 1]) + 1 for k in numbers if rows[k - 1]["level"] == "句"]
    w_ids = [rows[k - 1]["id"] for k in numbers if rows[k - 1]["level"] == "字"]
    res = autocut.undo(work, p_nums) if p_nums else {"restored": []}
    if w_ids:
        dp = os.path.join(work, "decisions.json")
        dec = json.load(open(dp, encoding="utf-8"))
        dec["word_keep"] = sorted(set(dec.get("word_keep", [])) | set(w_ids))
        json.dump(dec, open(dp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        res["restored"] = res.get("restored", []) + [r["ctx"] for r in rows if r["id"] in w_ids]
        print(json.dumps({"restored_words": w_ids}, ensure_ascii=False))
    return res

