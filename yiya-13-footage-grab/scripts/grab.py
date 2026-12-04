#!/usr/bin/env python3
"""抓取剪辑素材：只拿需要的那一段，起止扩到整句，每次下载自动登记来源。

用法（进度打在 stderr，结果是 stdout 的一行 JSON）：
  python3 -I grab.py fetch <链接> [--section 30:00-31:30] [--audio-only | --subs-only] [--out 目录]
        [--purpose 引用评论|教学|仅个人学习|已获授权|待定] [--publish-to 抖音,B站] [--flags 有可识别的人或商标] [--quote-ok 是]
        [--cookies-from-browser chrome --consent-this-time] [--no-snap]
        [--title 作品名 --author 作者 --source-page 原页面]   # 播客 RSS 直链时补元数据
  python3 -I grab.py resolve "节目名" [--episode "关键词"]   # 候选节目；给关键词就在同名节目整份 RSS 里搜那一期
  python3 -I grab.py resolve --feed <RSS地址> [--episode "关键词"]   # 不给关键词列最近 10 期
  python3 -I grab.py register <文件> --url <原页面> --platform 抖音 --author <作者> --purpose 引用评论 [...]
        # 学员用 App 自带保存拿到的文件，照样登记

退出码：0 成功；2 用法错；3 下载失败；4 平台不内置（抖音/小红书/视频号）；5 红线拒绝（付费/会员/DRM）；
       6 要登录但学员这次没同意；7 内网或非法地址；8 resolve 同名不同家或没有一期能明确对上，必须问学员。
平台：YouTube、B站（失败自动重试一次）、小宇宙单集（解析页面音频地址）、播客 RSS 直链；其余站点交给 yt-dlp 试，不保证。
本机 HTTPS 走代理时，yt-dlp 交给 ffmpeg 直连的分段下载会超时 → 自动退回「yt-dlp 自己下整条低清或只下音频，再本地截」。
"""
import argparse
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import findshow  # noqa: E402
import sources  # noqa: E402
from snapping import (END_PUNCT, combine_ends, has_punct, snap_in_window, snap_to_cues, trusted_end, next_trusted_end,  # noqa: E402,F401
                      snap_to_silence, words_to_sentences)

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Safari/605.1.15"
SUB_PREF = ["zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "zh-HK", "en", "en-US", "en-GB"]
NOT_BUILTIN = {  # 不内置：yt-dlp 不稳或没有提取器，替代工具要改系统代理或是 GPL（references/platforms.md）
    "抖音": ("douyin.com", "iesdouyin.com"),
    "小红书": ("xiaohongshu.com", "xhslink.com", "rednote.com"),
    "视频号": ("channels.weixin.qq.com", "finder.video.qq.com", "weixin.qq.com"),
}
PAID_DOMAINS = (  # 付费课程/知识付费平台：一律不抓（红线）
    "xiaoe-tech.com", "xiaoeknow.com", "dedao.cn", "igetget.com", "zsxq.com", "qianliao.tv", "qlchat.com",
    "weike.fm", "study.163.com", "ke.qq.com", "class.imooc.com", "geekbang.org", "time.geekbang.org",
    "udemy.com", "coursera.org", "skillshare.com", "masterclass.com", "zhihu.com/xen", "vip.iqiyi.com",
)
PAID_ERR = re.compile(r"members[- ]only|join this channel|premium|subscriber|drm|付费|购买|大会员|会员专享|"
                      r"requires payment|purchase|rental|this video is paid", re.I)
LOGIN_ERR = re.compile(r"sign in to confirm|login required|log in|cookies|private video|需要登录|请先登录|"
                       r"confirm you.?re not a bot|age[- ]restricted|412|-352", re.I)
NET_ERR = re.compile(r"connection (?:reset|aborted|refused)|timed? ?out|transporterror|temporary failure", re.I)
FAKE_IP = ipaddress.ip_network("198.18.0.0/15")  # 代理软件的 fake-ip 网段：只对域名放行


class GrabError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------- 时间 ----------
def parse_time(t):
    t = str(t).strip()
    if not t:
        raise ValueError("空时间")
    parts = t.split(":")
    if len(parts) > 3:
        raise ValueError(f"时间格式不对：{t}")
    sec = 0.0
    for p in parts:
        sec = sec * 60 + float(p)
    return sec


def parse_section(s):
    m = re.match(r"^\s*([\d:.]+)\s*[-–~～到]\s*([\d:.]+)\s*$", s or "")
    if not m:
        raise ValueError(f"时间段要写成 30:00-31:30，收到：{s}")
    a, b = parse_time(m.group(1)), parse_time(m.group(2))
    if b <= a:
        raise ValueError("时间段终点要晚于起点")
    return a, b


def hms(x):
    x = max(0.0, float(x))
    h, r = divmod(x, 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:06.3f}" if h else f"{int(m)}:{s:06.3f}"


def slug_time(x):
    m, s = divmod(int(x), 60)
    return f"{m:02d}m{s:02d}s"


# ---------- 地址检查 ----------
def platform_of(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    def on(*ds):
        return any(host == d or host.endswith("." + d) for d in ds)
    if on("youtube.com", "youtu.be", "youtube-nocookie.com"):
        return "YouTube"
    if on("bilibili.com", "b23.tv", "bilibili.tv"):
        return "B站"
    if on("xiaoyuzhoufm.com"):
        return "小宇宙"
    if on("xyzcdn.net"):
        return "小宇宙"
    for name, ds in NOT_BUILTIN.items():
        if on(*ds):
            return name
    return "其他"


def check_url(url, resolver=socket.getaddrinfo):
    """拒绝：非 http(s)、内网/回环/链路本地/云元数据地址、不内置平台、付费课程平台。返回平台名。
    ⚪ 借 kevinwatt/yt-dlp-mcp（MIT）src/modules/utils.ts 的「解析后再判地址」思路，代码自写。"""
    sp = urllib.parse.urlsplit(url or "")
    if sp.scheme not in ("http", "https") or not sp.hostname:
        raise GrabError(7, "只接受 http/https 链接")
    host = sp.hostname.lower()
    full = (host + sp.path).lower()
    if any(full == d or host == d or host.endswith("." + d) or full.startswith(d) for d in PAID_DOMAINS):
        raise GrabError(5, "这是付费课程/知识付费平台的内容，不抓。付费内容要用，请找作者或平台拿授权。")
    plat = platform_of(url)
    if plat in NOT_BUILTIN:
        raise GrabError(4, not_builtin_msg(plat))
    if host in ("localhost", "metadata.google.internal") or host.endswith((".local", ".internal", ".lan", ".home")):
        raise GrabError(7, f"拒绝内网地址：{host}")
    literal = None
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    try:
        addrs = {ipaddress.ip_address(a[4][0].split("%")[0]) for a in resolver(host, sp.port or 443)}
    except (socket.gaierror, OSError) as e:
        raise GrabError(3, f"解析不到这个网址（{e}），检查链接或网络")
    for a in addrs:
        if a in FAKE_IP and literal is None:
            continue  # 本机代理 fake-ip，真实地址由代理在外面解析
        if a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified:
            raise GrabError(7, f"拒绝内网地址：{host} → {a}")
    return plat


def not_builtin_msg(plat):
    return (f"{plat}本 skill 不内置抓取（{plat}要新鲜登录态、频繁改版，能用的工具要么要改系统代理装根证书、要么许可不适合课程）。"
            f"做法：在{plat} App 里点「分享 → 保存本地/下载」（作者关了下载就说明不允许，请私信作者要授权）；"
            "拿到文件后告诉我，我用 register 帮你登记来源（链接、作者、打算怎么用）。")


# ---------- 字幕 ----------
def _clean(t):
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_subs(text):
    """VTT 或 SRT → [{"s","e","t"}]。YouTube 自动字幕是滚动的（每条带着上一行），只取新增的最后一行并去重。"""
    cues, prev = [], None
    blocks = re.split(r"\n\s*\n", text.replace("\r", ""))
    tm = re.compile(r"((?:\d+:)?\d+:\d+[.,]\d+)\s*-->\s*((?:\d+:)?\d+:\d+[.,]\d+)")
    for b in blocks:
        lines = b.strip().split("\n")
        for i, ln in enumerate(lines):
            m = tm.search(ln)
            if not m:
                continue
            s, e = parse_time(m.group(1).replace(",", ".")), parse_time(m.group(2).replace(",", "."))
            body = [_clean(x) for x in lines[i + 1:] if _clean(x)]
            if not body or e - s < 0.05:
                break
            t = body[-1]
            if t == prev:
                if cues:
                    cues[-1]["e"] = max(cues[-1]["e"], e)
                break
            cues.append({"s": s, "e": e, "t": t})
            prev = t
            break
    for a, b in zip(cues, cues[1:]):  # 滚动字幕的时间会重叠，截到下一条开始
        if a["e"] > b["s"]:
            a["e"] = b["s"]
    return cues


def cues_in(cues, s, e):
    return [{"s": max(c["s"], s) - s, "e": min(c["e"], e) - s, "t": c["t"]} for c in cues if c["e"] > s and c["s"] < e]


def write_srt(cues, path):
    def ts(x):
        ms = int(round(x * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    with open(path, "w", encoding="utf-8") as f:
        for n, c in enumerate(cues, 1):
            f.write(f"{n}\n{ts(c['s'])} --> {ts(c['e'])}\n{c['t']}\n\n")


def choose_sub(info):
    """挑一条字幕：先人工字幕，再自动字幕里的原声（-orig 或视频语言）。只要一个语言代码，绝不用 en.* 通配（会去拉翻译字幕，立刻 429）。"""
    subs, auto = info.get("subtitles") or {}, info.get("automatic_captions") or {}
    for lang in SUB_PREF:
        if lang in subs:
            return lang, False
    for k in subs:
        if k != "live_chat" and k.startswith(("zh", "en")):
            return k, False
    lang0 = info.get("language") or ""
    for k in auto:
        if k.endswith("-orig"):
            return k, True
    if lang0 and lang0 in auto:
        return lang0, True
    if len(auto) == 1:
        return next(iter(auto)), True
    return None, False


# ---------- 停顿吸附（没有字幕时） ----------
def parse_silences(stderr):
    out, cur = [], None
    for ln in stderr.split("\n"):
        m = re.search(r"silence_start:\s*(-?[\d.]+)", ln)
        if m:
            cur = float(m.group(1))
        m = re.search(r"silence_end:\s*([\d.]+)", ln)
        if m and cur is not None:
            out.append((max(0.0, cur), float(m.group(1))))
            cur = None
    return out


# ---------- 外部命令 ----------
class Runner:
    def __init__(self):
        self.steps = []

    def run(self, cmd, timeout, label):
        t0 = time.time()
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            rc, out, err = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired as ex:
            rc, out = -9, ""
            err = (ex.stderr.decode() if isinstance(ex.stderr, bytes) else (ex.stderr or "")) + f"\n超时（{timeout} 秒）"
        except FileNotFoundError:
            rc, out, err = -1, "", f"找不到 {cmd[0]}"
        secs = round(time.time() - t0, 1)
        self.steps.append({"step": label, "ok": rc == 0, "secs": secs, "err": "" if rc == 0 else err.strip()[-300:]})
        log(f"[{label}] {'成功' if rc == 0 else '失败'} {secs}s")
        return rc, out, err


def ytdlp_base(cookies=None):
    cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--socket-timeout", "20", "--retries", "3"]
    if cookies:
        cmd += ["--cookies-from-browser", cookies]
    return cmd


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def xiaoyuzhou_episode(html):
    """小宇宙单集页 → 音频直链和元数据。读 __NEXT_DATA__，退回 og:audio。付费或私密就拒绝。"""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    ep = {}
    if m:
        try:
            ep = json.loads(m.group(1))["props"]["pageProps"].get("episode") or {}
        except (ValueError, KeyError, TypeError):
            ep = {}
    if ep.get("isPrivateMedia") or (ep.get("payType") not in (None, "", "FREE")):
        raise GrabError(5, "这一期是付费或私密节目，不抓。")
    audio = (ep.get("enclosure") or {}).get("url") or (ep.get("media") or {}).get("source", {}).get("url")
    if not audio:
        mm = re.search(r'<meta property="og:audio" content="([^"]+)"', html)
        audio = mm and mm.group(1)
    if not audio:
        raise GrabError(3, "页面里找不到音频地址（可能是节目页而不是单集页，或页面改版）")
    tm = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    pod = ep.get("podcast") or {}
    return {"audio": audio, "title": ep.get("title") or (tm and tm.group(1)) or "",
            "author": pod.get("title") or pod.get("author") or "", "duration": ep.get("duration")}


# ---------- 主流程 ----------
def next_version(path):
    root, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(f"{root}_v{n}{ext}"):
        n += 1
    return f"{root}_v{n}{ext}"


def get_info(R, url, plat, cookies):
    for k in range(2):
        rc, out, err = R.run(ytdlp_base(cookies) + ["-J", url], 90, f"读信息{'（重试）' if k else ''}")
        if rc == 0:
            return json.loads(out)
        if PAID_ERR.search(err):
            raise GrabError(5, "这是会员/付费/DRM 内容，不抓，也不用登录态去绕。")
        if plat != "B站" and not NET_ERR.search(err):
            break  # B站偶发错误、网络抖动才重试一次
    if LOGIN_ERR.search(err):
        raise GrabError(6, "这条要登录才能看。问学员：这一次同意读本机浏览器的登录态吗？同意才加 "
                           "--cookies-from-browser <浏览器> --consent-this-time（只用于这一次，不保存）。")
    raise GrabError(3, f"读不到视频信息：{err.strip()[-200:]}")


def bili_fix(k):
    """B站偶发 403/567：重试那一次加 Range 头（yt-dlp issue #17847 给的临时办法，本机实测有效）。"""
    return ["--add-headers", "Range:bytes=0-"] if k else []


def download_range(R, src, a, b, fmt, tmp, plat, audio_only, cookies):
    """先分段下载（yt-dlp 交给 ffmpeg）；失败就退回 yt-dlp 自带下载器下整条（低清或只音频）。返回 (文件, 文件起点秒, 方式)。"""
    tries = 2 if plat == "B站" else 1
    for k in range(tries):
        out = os.path.join(tmp, f"part{k}.%(ext)s")
        cmd = ytdlp_base(cookies) + ["-f", fmt, "--download-sections", f"*{hms(a)}-{hms(b)}", "-o", out] + bili_fix(k)
        if not audio_only:
            cmd += ["--merge-output-format", "mp4"]
        rc, _, err = R.run(cmd + [src], 150, f"分段下载{'（重试）' if k else ''}")
        got = [f for f in os.listdir(tmp) if f.startswith(f"part{k}.") and not f.endswith((".part", ".ytdl"))]
        if rc == 0 and got:
            return os.path.join(tmp, got[0]), a, "yt-dlp 分段"
        if PAID_ERR.search(err):
            raise GrabError(5, "这是会员/付费/DRM 内容，不抓。")
    fb = "ba[ext=m4a]/ba/b" if audio_only else \
        "bv*[height<=480][vcodec^=avc1]+ba/bv*[height<=480]+ba/b[height<=480]/wv*+ba/w"
    for k in range(tries):
        out = os.path.join(tmp, f"full{k}.%(ext)s")
        cmd = ytdlp_base(cookies) + ["-f", fb, "-o", out] + ([] if audio_only else ["--merge-output-format", "mp4"])
        cmd += bili_fix(k)
        rc, _, err = R.run(cmd + [src], 1200, f"整条下载后本地截{'（重试）' if k else ''}")
        got = [f for f in os.listdir(tmp) if f.startswith(f"full{k}.") and not f.endswith((".part", ".ytdl"))]
        if rc == 0 and got:
            return os.path.join(tmp, got[0]), 0.0, "yt-dlp 整条后本地截" + ("（只音频）" if audio_only else "（≤480p）")
    raise GrabError(3, f"下载失败：{err.strip()[-200:]}")


def local_cut(R, src, dst, start, end, audio_only):
    cmd = ["ffmpeg", "-hide_banner", "-y", "-ss", f"{start:.3f}", "-i", src, "-t", f"{end - start:.3f}"]
    if audio_only:
        cmd += ["-vn", "-c:a", "aac", "-b:a", "192k", dst]
    else:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst]
    rc, _, err = R.run(cmd, 900, "本地截取")
    if rc != 0:
        raise GrabError(3, f"本地截取失败：{err.strip()[-200:]}")


def asr_window(R, part, off, lo, hi, tmp, tag=""):
    """[lo, hi] 这一段用本机识别（Mac 苹果识别／Windows whisper）转成句子（绝对秒）；没装、取不出或一个字都没认出就返回 []。"""
    win, raw, best = os.path.join(tmp, "window.wav"), os.path.join(tmp, "words.json"), []
    rc, _, _ = R.run(["ffmpeg", "-hide_banner", "-y", "-ss", f"{lo - off:.3f}", "-i", part, "-t", f"{hi - lo:.3f}",
                      "-vn", "-ac", "1", "-ar", "16000", win], 120, "取识别窗口" + tag)
    import oscompat
    model = oscompat.asr_model("apple")  # Windows：~/.yiya/whisper/ 里的 whisper 模型；没有就退回按停顿切
    if rc != 0 or not model or (model != "apple" and not oscompat.whisper_cli()):
        return []
    if model != "apple":  # Windows：whisper.cpp 逐字识别（不会像苹果识别那样中途崩，跑一次就行）
        r = oscompat.whisper_words(win, raw, model, timeout=300)
        return words_to_sentences([json.dumps(w, ensure_ascii=False) for w in oscompat.read_words(raw)], lo) \
            if not r.returncode and os.path.exists(raw) else []
    if not shutil.which("auto-editor"):
        return []
    # auto-editor 31.10 的苹果识别对某些声音会中途崩溃（退出码 133，崩前认出的字已写盘）：换静音门槛再试，留认得最多的一次
    for th in (None, "0.02", "0.04"):
        if os.path.exists(raw):
            os.remove(raw)
        rc, _, _ = R.run(["auto-editor", "whisper", win, model] + oscompat.asr_args(model) + ["--format", "json",
                          "--split-words", "-o", raw] + (["-t", th] if th else []), 300,
                         "本机识别找句号" + tag + (f"（门槛 {th}）" if th else ""))
        if os.path.exists(raw):
            got = [json.dumps(w, ensure_ascii=False) for w in oscompat.read_words(raw)]  # whisper 拆开的半个汉字接回去
            best = got if rc == 0 or len(got) > len(best) else best
        if rc == 0:
            break
    return words_to_sentences(best, lo) if best else []


def snap_without_punct_subs(R, part, off, pa, pb, a, b, cues, tmp):
    """没有带标点的字幕：每一头按「本机识别句号 → 停顿 → 字幕条边界 → 不动」兜底，说明里分开写两头实际用了哪种。
    整窗识别中途崩溃时常只认出前半段（2026-12-04 g2 实测：60 秒窗三种门槛都崩，终点那头没句号，退回停顿切在列举中间
    「…笔记本」），所以哪一头没拿到句号，就只认那一头附近的短窗口（原时间往里 8 秒到取样边界）再找一次。"""
    sents = asr_window(R, part, off, pa, pb, tmp)
    asr = snap_in_window(sents, a, b, pa, pb) if sents and has_punct(sents) else None
    end_sents = sents
    s_ok = asr is not None and "起点没动" not in asr[2]
    e_ok = asr is not None and "终点没动" not in asr[2]
    s_new, e_new = (asr[0] if s_ok else a), (asr[1] if e_ok else b)
    notes = []
    if not s_ok and a - pa > 1.0:
        lo, hi = pa, min(pb, a + 8.0)
        ss = asr_window(R, part, off, lo, hi, tmp, "（起点附近）")
        if ss and has_punct(ss):
            r = snap_in_window(ss, a, a, lo, hi)
            if "起点没动" not in r[2]:
                s_new, s_ok = r[0], True
                notes.append("起点附近单独再认了一次")
    if not e_ok and pb - b > 1.0:
        lo, hi = max(pa, b - 8.0), pb
        es = asr_window(R, part, off, lo, hi, tmp, "（终点附近）")
        if es and has_punct(es):
            r = snap_in_window(es, b, b, lo, hi)
            if "终点没动" not in r[2]:
                e_new, e_ok, end_sents = r[1], True, es
                notes.append("终点附近单独再认了一次")
    if s_ok or e_ok:
        asr = (s_new, e_new, "按本机识别的句号扩到整句" + "".join("；" + x for x in notes)
               + ("" if s_ok else "；起点没动") + ("" if e_ok else "；终点没动"))
    sil = [(x + off, y + off) for x, y in detect_silence(R, part)]
    if asr and e_ok and not trusted_end(end_sents, asr[1], sil):
        nxt = next_trusted_end(end_sents, asr[1], sil, pb)
        asr = (asr[0], nxt, asr[2] + "；终点顺延到下一个完整句尾") if nxt else (asr[0], asr[1], asr[2] + "；终点不可信")
    return combine_ends(a, b, asr, sil, cues)


def detect_silence(R, path):
    _, _, err = R.run(["ffmpeg", "-hide_banner", "-i", path, "-vn", "-af", "silencedetect=n=-35dB:d=0.35",
                       "-f", "null", "-"], 300, "找停顿")
    return parse_silences(err)


def fetch(args):
    t0 = time.time()
    R = Runner()
    if args.cookies_from_browser and not args.consent_this_time:
        raise GrabError(6, "读浏览器登录态必须学员这一次明确同意：加 --consent-this-time 才执行。")
    plat = check_url(args.url)
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(out_dir, f".tmp-grab-{int(t0)}")
    os.makedirs(tmp, exist_ok=True)
    used_login = False
    try:
        a, b = parse_section(args.section) if args.section else (None, None)
        meta = {"title": args.title or "", "author": args.author or "", "page": args.source_page or args.url,
                "id": "", "duration": None, "license": ""}
        src, cues, info = args.url, [], {}
        if plat == "小宇宙" and "/episode/" in args.url:
            t1 = time.time()
            ep = xiaoyuzhou_episode(http_get(args.url))
            R.steps.append({"step": "解析小宇宙单集页", "ok": True, "secs": round(time.time() - t1, 1), "err": ""})
            src = ep["audio"]
            meta.update(title=meta["title"] or ep["title"], author=meta["author"] or ep["author"],
                        duration=ep["duration"], id=args.url.rstrip("/").rsplit("/", 1)[-1][:12])
            args.audio_only = True
        else:
            try:
                info = get_info(R, args.url, plat, None)
            except GrabError as ge:
                if ge.code != 6 or not args.cookies_from_browser:
                    raise
                info = get_info(R, args.url, plat, args.cookies_from_browser)
                used_login = True
            if info.get("availability") in ("premium_only", "subscriber_only"):
                raise GrabError(5, "这是会员/付费内容，不抓。")
            if info.get("availability") == "needs_auth" and not used_login:
                raise GrabError(6, "这条要登录才能看，需学员这一次同意读浏览器登录态。")
            meta.update(title=meta["title"] or info.get("title") or "",
                        author=meta["author"] or info.get("channel") or info.get("uploader") or "",
                        page=args.source_page or info.get("webpage_url") or args.url, id=str(info.get("id") or "")[:16],
                        duration=info.get("duration"), license=info.get("license") or "")
            lang, auto = choose_sub(info)
            if lang:
                cmd = ytdlp_base(args.cookies_from_browser if used_login else None) + [
                    "--skip-download", "--write-auto-subs" if auto else "--write-subs", "--sub-langs", lang,
                    "--sub-format", "vtt/srt/best", "-o", os.path.join(tmp, "subs.%(ext)s"), args.url]
                rc, _, _ = R.run(cmd, 90, f"抓字幕（{lang}{'，自动' if auto else ''}）")
                sf = [f for f in os.listdir(tmp) if f.startswith("subs.") and f.endswith((".vtt", ".srt"))]
                if rc == 0 and sf:
                    with open(os.path.join(tmp, sf[0]), encoding="utf-8", errors="replace") as fh:
                        cues = parse_subs(fh.read())
        dur = float(meta["duration"]) if meta["duration"] else None
        if a is None:
            a, b = 0.0, dur or 0.0
        if dur and b > dur:
            b = dur
        how = "未要求按句扩" if args.no_snap or not args.section else ""
        s2, e2 = a, b
        punct_subs = bool(cues) and has_punct(cues)
        if args.section and not args.no_snap and punct_subs:
            s2, e2, how = snap_to_cues(cues, a, b)
        tag = {"B站": "bili", "小宇宙": "xyz", "其他": "web"}.get(plat, plat)
        def name(x, y):
            return f"{tag}-{re.sub(r'[^A-Za-z0-9_-]', '', meta['id']) or 'clip'}-{slug_time(x)}-{slug_time(y)}"
        made = []
        if args.subs_only:
            if not cues:
                raise GrabError(3, "这条没有可用字幕（作者没上传、平台也没自动字幕）。要文字稿就抓音频后用识别。")
            if args.section and not args.no_snap and not punct_subs:
                s2, e2, how = snap_to_cues(cues, a, b)
            f = next_version(os.path.join(out_dir, name(s2, e2) + ".srt"))
            part = cues_in(cues, s2, e2) if args.section else cues
            write_srt(part, f)
            with open(f[:-4] + ".txt", "w", encoding="utf-8") as fh:
                fh.write("\n".join(c["t"] for c in part) + "\n")
            made += [(f, "字幕"), (f[:-4] + ".txt", "字幕")]
        else:
            pad = 3.0 if punct_subs or args.no_snap else 15.0  # 要靠本机识别找句号时多留一点
            pa, pb = max(0.0, s2 - pad), (min(dur, e2 + pad) if dur else e2 + pad)
            if not args.section:
                pa, pb = 0.0, None
            audio_only = bool(args.audio_only)
            fmt = "ba[ext=m4a]/ba/b" if audio_only else \
                "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]/b"
            if pb is None:
                cmd = ytdlp_base(args.cookies_from_browser if used_login else None) + [
                    "-f", fmt, "-o", os.path.join(tmp, "full.%(ext)s")] + ([] if audio_only else
                                                                           ["--merge-output-format", "mp4"])
                rc, _, err = R.run(cmd + [src], 1800, "整条下载")
                got = [f for f in os.listdir(tmp) if f.startswith("full.") and not f.endswith(".part")]
                if rc != 0 or not got:
                    raise GrabError(5 if PAID_ERR.search(err) else 3, f"下载失败：{err.strip()[-200:]}")
                part, off, method = os.path.join(tmp, got[0]), 0.0, "yt-dlp 整条"
            else:
                part, off, method = download_range(R, src, pa, pb, fmt, tmp, plat, audio_only,
                                                   args.cookies_from_browser if used_login else None)
            if args.section and not args.no_snap and not punct_subs:
                s2, e2, how = snap_without_punct_subs(R, part, off, pa, pb, a, b, cues, tmp)
                if dur:
                    e2 = min(e2, dur)
            ext = ".m4a" if audio_only else ".mp4"
            dst = next_version(os.path.join(out_dir, name(s2, e2) + ext))
            if args.section:
                local_cut(R, part, dst, s2 - off, e2 - off, audio_only)
            else:
                shutil.move(part, dst)
            made.append((dst, "音频" if audio_only else "视频"))
            if cues:
                sf = dst[:-len(ext)] + ".srt"
                write_srt(cues_in(cues, s2, e2) if args.section else cues, sf)
                made.append((sf, "字幕"))
        recs = []
        reg = os.path.join(out_dir, "sources.json")
        lic = meta["license"] or "未授权（平台标准许可）"
        for path, kind in made:
            rec = {
                "file": os.path.relpath(path, out_dir), "kind": kind, "platform": "播客RSS" if plat == "其他"
                and args.source_page else plat, "source_url": meta["page"], "title": meta["title"],
                "author": meta["author"] or "（页面没写作者，请补）", "license": lic,
                "license_url": "", "license_checked": "", "commercial": "待核",  # 能否商用看具体用途和授权，交人判断
                "attribution": f"{meta['author']}《{meta['title']}》{meta['page']}".strip(),
                "clip_start": round(s2, 3), "clip_end": round(e2, 3), "method": method if not args.subs_only
                else "yt-dlp 字幕", "used_login": used_login, "purpose": args.purpose,
                "publish_to": args.publish_to or "", "flags": args.flags or "", "quote_ok": args.quote_ok or "",
                "restriction": "引用须注明作者和作品名（著作权法第24条），只用说明问题所需的片段；发到平台不算个人学习",
                "note": how,
            }
            recs.append(sources.add(reg, rec))
        tell = tell_student(how, made, recs)
        result = {"ok": True, "platform": recs[0]["platform"], "files": [r["file"] for r in recs], "registry": reg,
                  "risk": [r["risk"] for r in recs], "asked": [a, b], "got": [round(s2, 3), round(e2, 3)],
                  "snap": how, "method": made and recs[0]["method"], "used_login": used_login,
                  "secs": round(time.time() - t0, 1), "steps": len(R.steps), "title": meta["title"],
                  "author": meta["author"], "tell_student": tell,
                  "risk_detail": [dict(sources.risk_detail(r), id=r["id"]) for r in recs]}
        return result, R
    finally:
        write_log(out_dir, args, R, t0)
        shutil.rmtree(tmp, ignore_errors=True)


def video_height(path):
    if not shutil.which("ffprobe"):
        return None
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    try:
        return int(p.stdout.strip().split("\n")[0])
    except ValueError:
        return None


def tell_student(how, made, recs, height=video_height):
    """交付时必须对学员明说的退回情况（不能只写在登记表 note 里）：低清、头尾没找到句界。"""
    out = []
    for path, kind in made:
        h = height(path) if kind == "视频" else None
        if h and h < 720:
            out.append(f"这条视频只拿到 {h}p 的低清版（高清分段下载没成功，退回了整条低清）。放进竖屏成片会糊。"
                       "要清楚的版本：换个不走代理的网络（比如手机热点）跟我说「重抓高清」，我再抓一次；"
                       "或者在原平台 App 里看能不能保存原画质，存好后我帮你登记。")
    for tag, word in (("起点", "开头"), ("终点", "结尾")):
        if f"{tag}按停顿" in how or f"{tag}按字幕条边界" in how or f"{tag}没找到句界" in how or f"{tag}不可信" in how:
            out.append(f"{word}没找到可靠的句号，是按说话停顿切的，可能没说完或带了上一句的尾巴。请听一下{word}几秒，"
                       f"不对就告诉我往{'前' if tag == '起点' else '后'}挪几秒。")
    for r in recs:
        if r.get("risk") == "红":
            d = sources.risk_detail(r)
            out.append(f"{r['id']} 是红档，先不能进成片：{d['why']}。" + (d["ask"] or ""))
    return out


def write_log(out_dir, args, R, t0):
    try:
        with open(os.path.join(out_dir, "grab-log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "url": args.url,
                                "section": args.section, "audio_only": bool(args.audio_only),
                                "subs_only": bool(args.subs_only), "secs": round(time.time() - t0, 1),
                                "steps": R.steps}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def ytsearch(query, n):
    R = Runner()
    rc, out, err = R.run(["yt-dlp", "--flat-playlist", "-J", f"ytsearch{n}:{query}"], 60, "YouTube 搜索")
    if rc != 0:
        raise RuntimeError(err.strip()[-200:])
    return json.loads(out).get("entries") or []


def resolve(args):
    """节目名 → 候选；--episode 在整份 RSS 里按关键词找某一期；同名不同家或对不上就退出码 8（见 findshow.py）。"""
    return findshow.resolve(args, http_get=http_get, ytsearch=ytsearch, check_url=check_url, log=log)


def register(args):
    """学员自己拿到的文件（App 保存、别人发来的、自己拍的）照样登记。"""
    out_dir = os.path.dirname(os.path.abspath(args.registry)) if args.registry else os.path.dirname(
        os.path.abspath(args.file))
    reg = args.registry or os.path.join(out_dir, "sources.json")
    if args.url and args.url.startswith("http"):
        try:
            check_url(args.url)
        except GrabError as ge:
            if ge.code in (5, 7):
                raise
    start, end = args.start, args.end
    if end is None and shutil.which("ffprobe"):
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                            args.file], capture_output=True, text=True)
        try:
            end = float(p.stdout.strip())
        except ValueError:
            end = None
    rec = {"file": os.path.abspath(args.file), "kind": args.kind, "platform": args.platform,
           "source_url": args.url or ("自有" if args.purpose == "自有" else ""), "title": args.title or "",
           "author": args.author or ("学员本人" if args.purpose == "自有" else ""),
           "license": args.license or ("自有" if args.purpose == "自有" else "未授权（平台标准许可）"),
           "license_url": args.license_url or "", "license_checked": args.license_checked or "",
           "commercial": args.commercial or ("可" if args.purpose == "自有" else "待核"),
           "attribution": args.attribution if args.attribution is not None else (
               "" if args.purpose == "自有" else f"{args.author or ''}《{args.title or ''}》{args.url or ''}"),
           "clip_start": start if start is not None else 0, "clip_end": end if end is not None else "",
           "method": args.method, "used_login": False, "purpose": args.purpose, "publish_to": args.publish_to or "",
           "flags": args.flags or "", "quote_ok": args.quote_ok or "", "restriction": args.restriction or (
               "自己拍的，随便用" if args.purpose == "自有" else
               "引用须注明作者和作品名（著作权法第24条），只用说明问题所需的片段；发到平台不算个人学习"),
           "note": args.note or ""}
    r = sources.add(reg, rec)
    d = sources.risk_detail(r)
    print(json.dumps({"ok": True, "id": r["id"], "risk": r["risk"], "why": d["why"], "ask": d["ask"],
                      "reminders": d["reminders"], "registry": reg}, ensure_ascii=False))
    return 0


def build_parser():
    ap = argparse.ArgumentParser(description="抓取剪辑素材并登记来源")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("url")
    f.add_argument("--section")
    g = f.add_mutually_exclusive_group()
    g.add_argument("--audio-only", action="store_true")
    g.add_argument("--subs-only", action="store_true")
    f.add_argument("--out", default="footage")
    f.add_argument("--purpose", default="待定", choices=sorted(sources.PURPOSES))
    f.add_argument("--publish-to")
    f.add_argument("--cookies-from-browser", choices=["chrome", "safari", "firefox", "edge", "brave"])
    f.add_argument("--consent-this-time", action="store_true")
    f.add_argument("--no-snap", action="store_true")
    f.add_argument("--flags", help="固定词表，如「有可识别的人或商标」")
    f.add_argument("--quote-ok", choices=["是"], help="学员确认引用评论三件事都做到了")
    f.add_argument("--title")
    f.add_argument("--author")
    f.add_argument("--source-page")
    r = sub.add_parser("resolve")
    r.add_argument("name", nargs="?")
    r.add_argument("--feed")
    r.add_argument("--episode", help="这一期的关键词，空格分开，标题＋简介里全部对上才算")
    g2 = sub.add_parser("register")
    g2.add_argument("file")
    g2.add_argument("--registry")
    g2.add_argument("--url")
    g2.add_argument("--platform", required=True)
    g2.add_argument("--kind", default="视频", choices=sorted(sources.KINDS))
    g2.add_argument("--title")
    g2.add_argument("--author")
    g2.add_argument("--license")
    g2.add_argument("--license-url")
    g2.add_argument("--license-checked")
    g2.add_argument("--commercial", choices=["可", "不可", "待核"])
    g2.add_argument("--attribution")
    g2.add_argument("--start", type=float)
    g2.add_argument("--end", type=float)
    g2.add_argument("--method", default="手动（App 保存）")
    g2.add_argument("--purpose", default="待定", choices=sorted(sources.PURPOSES))
    g2.add_argument("--publish-to")
    g2.add_argument("--flags")
    g2.add_argument("--quote-ok", choices=["是"])
    g2.add_argument("--restriction")
    g2.add_argument("--note")
    return ap


def main(argv):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "fetch":
            res, _ = fetch(args)
            print(json.dumps(res, ensure_ascii=False))
            return 0
        if args.cmd == "resolve":
            if not args.name and not args.feed:
                log("要给节目名，或 --feed RSS 地址")
                return 2
            return resolve(args)
        return register(args)
    except GrabError as ge:
        print(json.dumps({"ok": False, "code": ge.code, "message": ge.msg}, ensure_ascii=False))
        return ge.code
    except ValueError as ve:
        print(json.dumps({"ok": False, "code": 2, "message": str(ve)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    import oscompat  # Windows 默认 GBK：没开 UTF-8 模式就带 -X utf8 重跑自己
    oscompat.ensure_utf8(__file__)
    sys.exit(main(sys.argv[1:]))
