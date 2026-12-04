#!/usr/bin/env python3
"""路线 B：口播＋一堆素材 → 按句子配 B-roll 拼成片 → 剪映草稿（yiya-13-footage-edit）。
只用 Python 标准库＋ffmpeg/ffprobe＋auto-editor，不联网、不上传、不装东西。

  python3 -I assemble.py prep   <口播> <素材目录或文件...> --out <工作目录> [--words words.json] [--ranges cut_vN.ranges.json]
                                [--sources sources.json]
        口播最好是 auto-cut 出的 cut_vN.mp4，并给它的 words.json 和 cut_vN.ranges.json（逐字时间直接换算，不用再识别）；
        没给 --words 就调同目录 autocut.py transcribe 现识别。出：aroll.json、sheets/联系表、footage_index.todo.json、
        edit_plan.todo.json。模型看联系表把 todo 补全另存为 footage_index.json / edit_plan.json。
  python3 -I assemble.py check  <工作目录>          # 计划层检查：G1 8 秒、G2 相关度、G3 不盖露脸句、G5 来源、G6 时长；写 check.md
  python3 -I assemble.py render <工作目录>          # 检查不过不出片；过了出 final_vN.mp4＋剪映草稿 drafts/<名>-vN＋EDL＋SRT＋报告
  python3 -I assemble.py verify <工作目录> [--version N]   # 成片实测：G1 场景切换、G3 人声没被换、G4 响度、G7 草稿结构、G8 开头

原则：原片和素材只读（前后核对指纹）；版本只增（final_vN、<名>-vN）；拿不准的写进报告交模型看、学员点头。画面用 ffmpeg
overlay 合成、声音直接取口播原声（auto-editor 多轨没授权时限 720×576，12-04 实测 1280×720 被缩成 720×404）。
口播底部有烧录字幕时（prep 检测＋模型看 AROLL 联系表确认，edit_plan.subs_band），B-roll 和换景别铺满整幅，
B-roll 段字幕带那一条压暗当底，再把原片字幕笔画抠出来叠回去（换景别只叠字、不压暗）——不露原片背景、不截断人脸；
剪映草稿不加识别字幕轨。
prep 用 Apple Vision（osascript，零安装；人脸检测和嘴部帧差借 reframe.py 的函数）给口播逐秒打标签（说话/有大字/
静态图卡/没大脸），只有「说话」的时段能盖 B-roll；素材每段测「画面里有没有人在说话」，有就拦下（嘴型对不上）。
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jydraft  # noqa: E402
import planck  # noqa: E402
from asmutil import (BAND_DARK, die, dump, gray_at, import_shared, load_json, need, next_version,  # noqa: E402,F401
                     probe, run, scene_cuts, sha, TARGET_I, TARGET_TP)
from asmverify import verify  # noqa: E402

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mts"}
SHEET_STEP = 2.5        # 每 2.5 秒抽一帧（⚪ NarratoAI 纪录片模式 3 秒；短素材再密一点）
SHEET_MAX = 24          # 一张联系表最多 24 格，长素材自动拉大间隔
UNDER_DB = None         # G4：用 mixlib.BGM_UNDER_DB（-12）和 BGM_UNDER_OK（10.5–14，课稿 L2384「20%-30%」），和 audio-cut 同一标准
TAG_STEP = 1.0          # 口播每秒取一帧打标签（看有没有大脸、大字）
TEXT_JS = r"""
ObjC.import('Vision'); ObjC.import('Foundation');
function run(argv){
  var res=[];
  for (var k=0;k<argv.length;k++){
    var req=$.VNRecognizeTextRequest.alloc.init;
    req.recognitionLevel=0; req.usesLanguageCorrection=false; req.recognitionLanguages=$(['zh-Hans','en-US']);
    var h=$.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(argv[k]),$({}));
    var err=Ref(); h.performRequestsError($([req]),err);
    var r=req.results, out=[];
    if (r) for (var i=0;i<r.count;i++){var b=r.objectAtIndex(i).boundingBox;
      out.push([b.origin.x,b.origin.y,b.size.width,b.size.height]);}
    res.push(out);
  }
  return JSON.stringify(res);
}
"""


def gray_frames(path, dur, n=24, size=planck.SUBS_GRID):
    """均匀抽 n 帧，缩成灰度小图（bytes 列表），给烧录字幕检测用。"""
    w, h = size
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-an", "-vf",
                        f"fps={n}/{max(dur, 0.1):.3f},scale={w}:{h},format=gray", "-f", "rawvideo", "-"], capture_output=True)
    b = r.stdout
    return [b[i:i + w * h] for i in range(0, len(b) - w * h + 1, w * h)]


def detect_subs(path, dur, H):
    """画面底部有没有烧录字幕（planck.subs_band 的规则）。返回 {"found","y0"(原尺寸字幕带上沿),"rows","hit"}。"""
    sw, sh = planck.SUBS_GRID
    res = planck.subs_band(gray_frames(path, dur), sw, sh)
    if res["found"]:
        res["y0"] = planck.band_top(res["rows"], sh, H)
    return res


def vision():
    """reframe.py（路线 A，同包）里的 Apple Vision 人脸检测、嘴部帧差、画面动静。不是 Mac 或导入失败返回 None。"""
    try:
        import reframe
        return reframe
    except Exception:  # noqa: BLE001  导不进来就当没有 Vision，标签写「未知」交模型看图
        return None


def look(src, times, tmp):
    """取样帧的人脸框和文字框（都换成左上原点、归一化）。返回 (faces, texts)，检测失败的帧为 None。"""
    rf = vision()
    if rf is None or not times:
        return [None] * len(times), [None] * len(times)
    paths = rf.grab_frames(src, times, tmp)
    faces, err = rf.detect_faces(paths)
    ok = [p for p in paths if p]
    out, err2 = rf.osa(TEXT_JS, ok) if ok else (None, "没截到帧")
    texts = [None] * len(paths)
    if not err2:
        it = iter(json.loads(out))
        texts = [[[x, 1 - y - h, w, h] for x, y, w, h in next(it)] if p else None for p in paths]
    return faces, texts


def tag_aroll(path, dur, cuts, band_frac):
    """口播逐秒打标签（planck.label_of）：按镜头切换分段，每段每秒取一帧看脸和字；没大脸的镜头再测动不动（静态图卡）。"""
    rf = vision()
    bounds = [0.0] + [c for c in cuts if 0 < c < dur] + [dur]
    times, shot = [], []
    for k, (a, b) in enumerate(zip(bounds, bounds[1:])):
        n = max(1, int((b - a) / TAG_STEP))
        times += [round(a + (b - a) * (i + 0.5) / n, 2) for i in range(n)]
        shot += [k] * n
    tmp = tempfile.mkdtemp(prefix="tag-")
    try:
        faces, texts = look(path, times, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tags = [planck.frame_tag(f, x, band_frac) for f, x in zip(faces, texts)]
    static = {}
    for k in set(shot):
        if rf and any(t is not None and t["face_h"] < planck.FACE_BIG for t, s in zip(tags, shot) if s == k):
            m = rf.motion(path, bounds[k], bounds[k + 1])
            static[k] = m is not None and m < rf.STATIC_TH
    return [{"t": t, "end": bounds[s + 1], "label": planck.label_of(g, static.get(s, False)), **(g or {})}
            for t, s, g in zip(times, shot, tags)]


def talking_segment(media, a, b, W, H):
    """素材一段 [a, b] 里有没有人在说话：取样找脸，有清楚的脸就测最大那张脸的嘴部帧差（只看前 6 秒）。"""
    rf = vision()
    if rf is None:
        return {"face_h": None, "mouth": None, "talking_auto": None}
    n = max(2, min(4, int(b - a)))
    times = [round(a + (b - a) * (i + 0.5) / n, 2) for i in range(n)]
    tmp = tempfile.mkdtemp(prefix="talk-")
    try:
        faces, _ = rf.detect_faces(rf.grab_frames(media, times, tmp))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    hs = [max([f[3] for f in fs] or [0.0]) if fs is not None else None for fs in faces]
    mouth = None
    big = [max(fs, key=lambda f: f[3]) for fs in faces if fs and max(f[3] for f in fs) >= planck.FOOT_FACE]
    if big and len(big) * 2 >= n:
        box = [sorted(x[i] for x in big)[len(big) // 2] for i in range(4)]
        e = rf.mouth_motion(media, a, min(b, a + 6.0), [box], W, H)[0]
        mouth = round(sorted(e)[len(e) // 2], 2) if e else None
    return {"face_h": max([h for h in hs if h is not None] or [0.0]), "mouth": mouth,
            "talking_auto": planck.talking_of(hs, mouth)}


# ---------- prep ----------
def load_aroll(aroll, words_p, ranges_p, work):
    info = probe(aroll)
    if not info["video"] or not info["has_audio"]:
        die("口播文件要同时有画面和声音", "B-roll 只盖画面，声音全靠口播", "换成口播成片（auto-cut 出的 cut_vN.mp4）")
    if words_p is None:
        ac = os.path.join(HERE, "autocut.py")
        r = run([sys.executable, "-I", ac, "transcribe", aroll, "--out", os.path.join(work, "aroll-words")])
        words_p = os.path.join(work, "aroll-words", "words.json")
        if r.returncode or not os.path.exists(words_p):
            die("口播识别失败：" + (r.stderr or r.stdout).strip()[-200:], "没有逐字时间，没法按句子配画面",
                "先用 yiya-13-auto-cut 粗剪，再把它的 words.json 和 cut_vN.ranges.json 传进来")
    words = json.load(open(words_p, encoding="utf-8"))["words"]
    if ranges_p:
        rg = json.load(open(ranges_p, encoding="utf-8"))
        words = planck.map_words(words, rg["ranges"], float(rg.get("speed") or 1.0))
    if not words:
        die("口播里没识别出字", "没法按句子配画面", "确认口播有人声；或者换 auto-cut 的 words.json")
    sents = planck.sentences(words)
    cuts, subs = scene_cuts(aroll), detect_subs(aroll, info["dur"], info["h"])
    tags = tag_aroll(aroll, info["dur"], cuts, subs["y0"] / info["h"] if subs["found"] else 1.0)
    return {"path": os.path.abspath(aroll), "sha256": sha(aroll), "dur": info["dur"], "w": info["w"], "h": info["h"],
            "fps": info["fps"], "channels": info["channels"], "words": words, "sentences": sents, "cuts": cuts,
            "subs": subs, "tags": tags,
            "words_from": os.path.abspath(words_p), "ranges_from": os.path.abspath(ranges_p) if ranges_p else None}


def list_footage(items):
    files = []
    for it in items:
        if os.path.isdir(it):
            files += sorted(p for p in glob.glob(os.path.join(it, "*")) if os.path.splitext(p)[1].lower() in VIDEO_EXT)
        elif os.path.isfile(it):
            files.append(it)
    return [os.path.abspath(f) for f in files]


def normalize_media(src, info, dst):
    """剪映和渲染都吃得最稳的格式：H.264 / yuv420p，保持原分辨率和方向（⚪ videoflows 坑：非 H.264 会被上游
    转成 1920×1080 加黑边、竖屏压扁）。已经是 H.264/yuv420p 且没旋转标记的原样引用，不复制。"""
    if info["codec"] == "h264" and info["pix_fmt"] == "yuv420p" and not info["rotation"]:
        return src, []
    fixes = []
    if info["codec"] != "h264":
        fixes.append(f"编码是 {info['codec']}，已转成 H.264 副本（原文件没动）")
    if info["pix_fmt"] != "yuv420p":
        fixes.append(f"像素格式 {info['pix_fmt']}，已转成 yuv420p")
    if info["rotation"]:
        fixes.append(f"带 {info['rotation']} 度旋转标记，已按实际方向转正")
    r = run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", src, "-c:v", "libx264", "-crf", "18", "-preset", "fast",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", dst])
    if r.returncode:
        die(f"{os.path.basename(src)} 转码失败：{r.stderr.strip()[-160:]}", "这段素材用不了", "在剪映里导出一遍再放进来")
    return dst, fixes


def contact_sheet(media, dur, out):
    """每 SHEET_STEP 秒一帧，拼成一张 4 列联系表（本机 ffmpeg 没有 drawtext，格子上不写时间，时间在 frame_times 里）。"""
    step = max(SHEET_STEP, dur / SHEET_MAX)
    times = [round(t * step + min(0.5, dur / 4), 2) for t in range(int(dur // step) + 1) if t * step < dur - 0.2]
    times = times or [round(dur / 2, 2)]
    cols = min(4, len(times))
    rows = (len(times) + cols - 1) // cols
    vf = (f"fps=1/{step:.3f},scale=320:180:force_original_aspect_ratio=decrease,"
          f"pad=320:180:(ow-iw)/2:(oh-ih)/2:color=gray,tile={cols}x{rows}:padding=4:color=white")
    r = run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", str(times[0]), "-i", media, "-vf", vf,
             "-frames:v", "1", "-q:v", "3", out])
    if r.returncode:
        die(f"联系表生成失败：{r.stderr.strip()[-160:]}", "模型看不到这段素材", "检查素材能不能正常播放")
    return times, f"{cols} 列 × {rows} 行，从左到右、从上到下依次是 frame_times 里的时间点"


def prep(aroll, footage, work, words_p=None, ranges_p=None, registry=None):
    need("ffmpeg")
    need("ffprobe")
    work = os.path.abspath(work)
    for d in ("sheets", "media"):
        os.makedirs(os.path.join(work, d), exist_ok=True)
    ar = load_aroll(aroll, words_p, ranges_p, work)
    dump(ar, os.path.join(work, "aroll.json"))
    contact_sheet(aroll, ar["dur"], os.path.join(work, "sheets", "AROLL.jpg"))  # 模型据此确认口播底部有没有烧录字幕
    files = list_footage(footage)
    if not files:
        die("素材目录里没找到视频", "没有 B-roll 可配", "把素材视频放进一个文件夹再传进来")
    reg = set()
    if registry and os.path.exists(registry):
        miss = {m["file"] for m in import_shared("sources").check(registry, files) if m["missing"] == ["未登记"]}
        reg = {f for f in files if f not in miss}
    clips, inputs = [], {ar["path"]: ar["sha256"]}
    for k, f in enumerate(files, 1):
        cid = f"F{k:02d}"
        info = probe(f)
        if not info["video"]:
            continue
        inputs[f] = sha(f)
        media, fixes = normalize_media(f, info, os.path.join(work, "media", f"{cid}.mp4"))
        orient = "竖" if info["h"] > info["w"] else ("横" if info["w"] > info["h"] else "方")
        if orient != ("竖" if ar["h"] > ar["w"] else "横"):
            fixes.append(f"{orient}屏素材放进{'竖' if ar['h'] > ar['w'] else '横'}屏成片：成片里自动加模糊背景，不拉伸")
        times, layout = contact_sheet(media, info["dur"], os.path.join(work, "sheets", f"{cid}.jpg"))
        cuts = [c for c in scene_cuts(media) if 0.5 < c < info["dur"] - 0.5]
        cs = detect_subs(media, info["dur"], info["h"])
        if cs["found"]:  # 只是提示：素材自带别人的字幕，配的时候写 crop_bottom 裁掉（模型看联系表定）
            fixes.append(f"底部疑似有烧录字幕（{cs['y0']} 像素以下），配它时可写 crop_bottom: "
                         f"{min(0.4, round(1 - cs['y0'] / info['h'], 2))}")
        bounds = [0.0] + cuts + [round(info["dur"], 3)]
        talk = [talking_segment(media, a, b, info["w"], info["h"]) for a, b in zip(bounds, bounds[1:])]
        clips.append({"id": cid, "file": f, "media": media, "dur": round(info["dur"], 3), "w": info["w"], "h": info["h"],
                      "codec": info["codec"], "orientation": orient, "has_audio": info["has_audio"], "fixes": fixes,
                      "origin": "外来" if f in reg else "?", "sheet": f"sheets/{cid}.jpg", "frame_times": times,
                      "sheet_layout": layout,
                      "segments": [{"in": a, "out": b, "usable": True, "desc": "", "shot_size": "", "text_on_screen": "",
                                    "talking": t["talking_auto"], **t} for (a, b), t in zip(zip(bounds, bounds[1:]), talk)]})
    dump({"inputs": inputs}, os.path.join(work, "inputs.json"))
    note = ("模型看 sheets/ 里每张联系表补全：每段 desc（画面里有什么、谁在做什么）、shot_size（特写/近景/中景/全景/屏幕）、"
            "text_on_screen（画面上的字，没有写空）、usable（糊了、晃了、有水印的写 false，可拆段改 in/out）；"
            "talking（画面里有人在说话、嘴在动＝true；脚本已按人脸＋嘴部帧差预填，talking_auto 是机测值。机测 true 的段"
            "check 一律拦下——嘴型对不上口播，像盗片；看图确认其实没在说话，才在这段写 talking_ok: 理由）；"
            "origin：自己拍的写「自拍」，别处来的写「外来」（外来的必须在 sources.json 登记）。补完另存为 footage_index.json。")
    dump({"note": note, "sources": os.path.abspath(registry) if registry else None, "clips": clips},
         os.path.join(work, "footage_index.todo.json"))
    sents = ar["sentences"]
    sb = ar["subs"]
    subs_note = (f"prep 测到口播底部有烧录字幕（字幕带上沿约 {sb['y0']} 像素，画面高 {ar['h']}）：B-roll 只盖这条线以上，"
                 "换景别以上方区域为中心放大，字幕带原样保留，剪映草稿不再加识别字幕轨。看 sheets/AROLL.jpg 确认："
                 "位置不对改 subs_band.y0，其实没有字幕改成 null。" if sb["found"] else
                 "prep 没测到口播底部有烧录字幕（subs_band=null）。看 sheets/AROLL.jpg：其实有字幕就写 {\"y0\": 字幕上沿像素}。")
    dump({"note": "逐句看 footage_index.json 选段，补全 broll 后另存为 edit_plan.json。每段：line=句子编号、cue=这句里画面开始的"
                  "原话片段、clip=素材编号、in=素材入点秒、dur=1.5–8 秒、relevance=证明/说明/仅氛围/无关、reason=引用画面描述。"
                  "hook / cta 里的句子要露脸，不盖 B-roll。bgm 写音乐文件路径和 origin（自拍=自己做的/外来）。"
                  "zoom（换景别）scale 1.15–2，默认 1.25；起止会自动挪到最近的句界（换气处），snap: false 可关；"
                  "放大时护住本人额头，check 提示字卡会被字幕压住时可写 frame: \"text\" 改护字卡。"
                  "check 报出 8 秒空档又没有能盖的素材时，在 g1_ideas 写花字建议 {at, text}（text 从那句原话原样挑），"
                  "只进学员报告、不进成片。",
          "subs_note": subs_note, "subs_band": {"y0": sb["y0"]} if sb["found"] else None,
          "aroll_note": "口播逐秒标签（看 aroll_tags）：只有「说话」（人正对镜头、画面上方没有大字）的时段能盖 B-roll；"
                        "「有大字」（字卡、图卡、录屏）「静态图卡」「没大脸」（空镜、演示、背影）是原片自带的画面，不盖。"
                        "换景别不能放在没有大脸的时段。标签错了（看 AROLL 联系表确认）就在那一段写 cover_ok: 理由。",
          "aroll_tags": planck.stretches(ar["tags"]),
          "hook": [sents[0]["id"]], "cta": [sents[-1]["id"]] if len(sents) > 1 else [], "bgm": None,
          "sentences": [{k: s[k] for k in ("id", "text", "s", "e")} for s in sents], "broll": [], "zoom": []},
         os.path.join(work, "edit_plan.todo.json"))
    print(json.dumps({"aroll_dur": ar["dur"], "sentences": len(sents), "clips": len(clips),
                      "aroll_subs": {k: sb.get(k) for k in ("found", "y0", "hit")},
                      "aroll_coverable_s": round(sum(x["to"] - x["from"] for x in planck.stretches(ar["tags"])
                                                     if x["label"] == planck.COVERABLE), 1),
                      "talking_segments": [f"{c['id']}@{g['in']}" for c in clips for g in c["segments"] if g["talking"]],
                      "sheets": [c["sheet"] for c in clips], "fixes": {c["id"]: c["fixes"] for c in clips if c["fixes"]}},
                     ensure_ascii=False))


# ---------- check ----------
def flower_note(f):
    """check.md 里一处空档的花字建议：模型挑过的字、挑错的原因、或者请模型挑（写进 edit_plan.g1_ideas）。"""
    if not f:
        return ""
    if f.get("text"):
        return f"\n  - 花字建议：{f['at']:.1f} 秒「{f['phrase'][:30]}」→ 弹「{f['text']}」（g1_ideas，只进报告不进成片）"
    why = f"（g1_ideas 那条{f['bad']}）" if f.get("bad") else ""
    return (f"\n  - 没有能盖的素材：在 edit_plan.json 的 g1_ideas 写 {{\"at\": {f['at']:.1f}, \"text\": \"…\"}}——"
            f"从这句原话里原样挑 2–12 个最关键的字：「{f['phrase'][:40]}」{why}；学员报告照写，成片不加字")


def check(work, quiet=False):
    work = os.path.abspath(work)
    ar = load_json(os.path.join(work, "aroll.json"), "口播信息")
    index = load_json(os.path.join(work, "footage_index.json"), "素材索引")
    plan = load_json(os.path.join(work, "edit_plan.json"), "剪辑计划")
    items, blocks, warns = planck.resolve(plan, ar, index)
    clips = {c["id"]: c for c in index["clips"]}
    band = planck.band_of(plan, ar)
    if band is not None and not ar["h"] * 0.5 <= band < ar["h"]:
        blocks.append(f"subs_band.y0={band} 不对：字幕带上沿要在画面下半部（{ar['h'] // 2}–{ar['h'] - 1} 像素）")
    # G5 来源：外来素材必须登记且字段齐；不知道是不是自拍的先问学员
    reg = index.get("sources") or plan.get("sources")
    used_files = []
    for cid in sorted({x["clip"] for x in items if x["kind"] == "broll"}):
        c = clips[cid]
        if c.get("origin") == "?":
            blocks.append(f"{cid}（{os.path.basename(c['file'])}）不知道是不是学员自己拍的：问一句，自拍写「自拍」，否则登记来源（G5）")
        elif c.get("origin") != "自拍":
            used_files.append(c["file"])
    bgm = plan.get("bgm")
    if bgm:
        if not os.path.isfile(bgm.get("file", "")):
            blocks.append(f"BGM 文件找不到：{bgm.get('file')}")
        elif bgm.get("origin") != "自拍":
            used_files.append(os.path.abspath(bgm["file"]))
    risks = {}
    if used_files:
        if not reg or not os.path.exists(reg):
            blocks += [f"{os.path.basename(f)} 是外来素材，但没有 sources.json 登记表（G5）" for f in used_files]
        else:
            src = import_shared("sources")
            for m in src.check(reg, used_files):
                blocks.append(f"{os.path.basename(m['file'])} 来源登记缺：{'、'.join(m['missing'])}（G5，补齐再出片）")
            rows = {os.path.basename(str(r.get("file", ""))): r for r in json.load(open(reg, encoding="utf-8"))}
            for f in used_files:
                r = rows.get(os.path.basename(f))
                if r:
                    risks[os.path.basename(f)] = src.risk(r)
                    if risks[os.path.basename(f)] == "红":
                        blocks.append(f"{os.path.basename(f)} 来源风险红档（{r.get('restriction', '')}），默认不进成片")
                    elif risks[os.path.basename(f)] == "黄":
                        warns.append(f"{os.path.basename(f)} 来源黄档：发布前请学员看一眼用途限制（{r.get('restriction', '')}）")
    # G8 前 3 秒：第一句应是钩子
    sents = ar["sentences"]
    if sents and sents[0]["id"] not in plan.get("hook", []):
        warns.append(f"成片第一句「{sents[0]['text'][:20]}」不是标的钩子句：钩子要在 auto-cut 里提到最前（课稿 L2378）")
    # G1 计划层：口播自身的镜头切换＋B-roll/换景别的进出
    gaps = planck.static_gaps(planck.plan_events(items, ar.get("cuts", [])), ar["dur"])
    used_ids = {x["clip"] for x in items if x["kind"] == "broll"}
    spare = [f"{c['id']}（{s['desc'][:14]}）" for c in index["clips"] if c["id"] not in used_ids
             for s in [next((g for g in c.get("segments", []) if g.get("usable", True) and g.get("desc")
                             and not (g.get("talking") or g.get("talking_auto"))), None)] if s]  # 有人说话的段不推荐
    g1 = [planck.suggest(g, sents, plan, spare, ar.get("tags"), ar["words"]) for g in gaps]
    res = {"pass": not blocks, "blocks": blocks, "warns": warns, "g1": g1, "items": items, "risks": risks, "band": band}
    lines = ["# 剪辑计划检查", "", f"- 结论：{'可以出片' if not blocks else '有 ' + str(len(blocks)) + ' 处要先改，改完再出片'}"]
    lines += [f"- ⛔ {b}" for b in blocks] + [f"- ⚠ {w}" for w in warns]
    lines.append(f"- 口播原字幕：{band} 像素以下是烧录字幕带——B-roll 只盖上方 {band} 像素，换景别以上方为中心放大，"
                 "字幕带原样保留；剪映草稿不加识别字幕轨" if band else "- 口播原字幕：没有（B-roll 和换景别用整幅画面）")
    if ar.get("tags"):
        lines += ["", "## 口播镜头标签（只有「说话」能盖 B-roll）"]
        lines += [f"- {x['from']:.1f}–{x['to']:.1f} 秒：{x['label']}" for x in planck.stretches(ar["tags"])]
    lines += ["", "## 8 秒检查（课稿 L2394、L2405：任何画面超过 8 秒不变就要加变化）"]
    lines += [f"- {g['from']:.1f}–{g['to']:.1f} 秒（{g['len']} 秒没变化）：「{g['text']}」→ 建议**{g['suggest']}**"
              f"（也可：{'、'.join(g['also'])}）" + (f"；没用过的素材：{'、'.join(g['spare'])}" if g["suggest"] == "切素材" else "")
              + flower_note(g.get("flower")) for g in g1] or ["- 没有超过 8 秒不变的地方（按计划算；出片后 verify 再实测一遍）"]
    lines += ["", "## 画面层（时间顺序）", "| # | 类型 | 秒 | 时长 | 对应原句 | 素材 | 相关度 | 理由 |", "|---|---|---|---|---|---|---|---|"]
    lines += [f"| {k} | {x['tag']} | {x['at']:.1f} | {x['dur']:.1f} | {x['text'][:26]} | "
              + (f"{x['clip']} {x['in']:.1f}s" if x["kind"] == "broll" else f"本人放大×{x['scale']}")
              + f" | {x.get('relevance', '—')} | {x['reason'][:40]} |" for k, x in enumerate(items, 1)]
    with open(os.path.join(work, "check.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if not quiet:
        print(json.dumps({k: res[k] for k in ("pass", "blocks", "warns")} | {"g1_gaps": len(g1)}, ensure_ascii=False))
    return res


# ---------- render ----------
def cook(src, start, dur, w, h, fps, out, zoom=None, crop_bottom=0.0, same_shape=True, band=None, band_src=None,
         band_at=0.0, rows=None, crop=None):
    """把一段画面做成和口播同尺寸、同帧率、无声的小片（render 里按时间 overlay 盖上去）。
    比例不同（竖屏进横屏）：原画等比放进中间，背景用同一画面放大模糊填满，不拉伸、不留黑边。
    zoom：换景别——从口播画面裁 1/zoom 再放大回原尺寸（课稿 L2398同一段素材放大裁出不同景别），裁框见 planck.zoom_crop（crop＝render 算好的裁框）。
    crop_bottom：素材下沿有烧录字幕或章节条时先裁掉这个比例（不然别人的字幕和口播打架），再放大填满。
    band：口播底部烧录字幕带上沿（像素）。有它时画面照样铺满整幅，字幕带那一条压暗（BAND_DARK）当底，再把口播同一时刻
    （band_src 的 band_at 秒起）的原字幕抠出来叠上——不露原片背景、不截断 B-roll 里的人（评测 12-04 P1 接缝）。"""
    n = max(1, int(round(dur * fps)))
    tail = f"setsar=1,fps={fps},setpts=N/({fps}*TB),format=yuv420p"  # 时间戳从 0 逐帧重排：入点不在帧格上时，
    pad = min(planck.KEY_PAD, band or 0)  # 抠字、擦字时连字幕带上方 pad 行一起看，好认出从上面伸进来的大块
    if zoom:                                                             # 画面和字幕带两路才不会错开一帧
        x, y, cw, ch = crop or planck.zoom_crop(w, h, zoom, band)
        pre = ""
        if band:  # 裁框带进了原字幕那几行：放大前先擦掉，放大后再叠回同一时刻的原字幕（第三轮盲评：残影）
            pre = (f"split[zf][zs];[zs]crop={w}:{pad + h - band}:0:{band - pad},{planck.unsub(w, h - band, rows, pad)}[zb];"
                   f"[zf][zb]overlay=0:{band}:format=auto,")
        fc = f"[0:v]{pre}crop={cw}:{ch}:{x}:{y},scale={w}:{h},{tail}[top]"
    else:
        pre = f"crop=iw:ih*{1 - crop_bottom:.4f}:0:0," if crop_bottom else ""
        fill = "increase,crop={w}:{h}" if same_shape and (crop_bottom or band) else "decrease"
        fc = (f"[0:v]{pre}split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
              f"boxblur=20:2[bg];[b]scale={w}:{h}:force_original_aspect_ratio={fill.format(w=w, h=h)}[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2,{tail}[top]")
    ins = ["-ss", f"{start:.3f}", "-i", src]
    if band:  # 换景别不压暗：放大后画面下沿本来就接着人像，只把原字幕叠上去（压暗反而在人身上横一条暗带）
        bh, k = h - band, (1.0 if zoom else BAND_DARK)
        ins += ["-ss", f"{band_at:.3f}", "-i", band_src]
        fc += (f";[top]split[tu][td];[tu]crop={w}:{band}:0:0[u];[td]crop={w}:{bh}:0:{band},"
               f"lutyuv=y=val*{k}:u=128+(val-128)*{k}:v=128+(val-128)*{k}[dk];[u][dk]vstack=inputs=2[base];"
               f"[1:v]crop={w}:{pad + bh}:0:{band - pad},{tail},{planck.sub_key(w, bh, rows, pad)}[txt];"
               f"[base][txt]overlay=0:{band}:format=auto,{tail}[o]")
    else:
        fc = fc[:-len("[top]")] + "[o]"
    r = run(["ffmpeg", "-nostdin", "-y", "-v", "error"] + ins + ["-filter_complex", fc, "-map", "[o]"] +
            ["-an", "-frames:v", str(n), "-c:v", "libx264", "-crf", "18", "-preset", "fast", out])
    if r.returncode:
        die(f"切画面失败：{r.stderr.strip()[-160:]}", "这一版出不了", "把报错告诉我")
    return n


def check_inputs(work):
    bad = [p for p, h in load_json(os.path.join(work, "inputs.json"), "原文件指纹")["inputs"].items()
           if not os.path.exists(p) or sha(p) != h]
    if bad:
        die("原片或素材变了：" + "、".join(os.path.basename(b) for b in bad), "按旧索引剪会对不上",
            "原文件只读；若是故意换了素材，重新跑 prep")


def render(work, name=None):
    need("ffmpeg")
    work = os.path.abspath(work)
    res = check(work, quiet=True)
    if not res["pass"]:
        die("剪辑计划没过检查：" + "；".join(res["blocks"][:4]), "这一版不出片", "看 check.md，改 edit_plan.json 后再 render")
    check_inputs(work)
    ar = load_json(os.path.join(work, "aroll.json"), "口播信息")
    if sha(ar["path"]) != ar["sha256"]:
        die("口播文件和 prep 时不是同一个了", "逐字时间会错位", "重新跑 prep")
    plan = load_json(os.path.join(work, "edit_plan.json"), "剪辑计划")
    clips = {c["id"]: c for c in load_json(os.path.join(work, "footage_index.json"), "素材索引")["clips"]}
    n = next_version(work)
    vd = os.path.join(work, f"v{n}")
    os.makedirs(vd, exist_ok=True)
    shutil.copy(os.path.join(work, "edit_plan.json"), os.path.join(vd, "edit_plan.json"))
    fps, W, H = ar["fps"], ar["w"], ar["h"]
    total_f = int(round(ar["dur"] * fps))
    layer, band = [], res["band"]
    dump({"warns": res["warns"]}, os.path.join(vd, "warns.json"))
    rows = planck.band_rows(ar, band) if band else None
    for k, x in enumerate(res["items"], 1):
        p = os.path.join(vd, f"layer{k:02d}.mp4")
        st = int(round(x["at"] * fps))  # 小片落在第 st 帧；原字幕也从这一帧取，不然字幕换行处会差一帧
        bk = {"band": band, "band_src": ar["path"], "band_at": st / fps, "rows": rows}
        if x["kind"] == "zoom":  # 裁框一次算好，成片和剪映草稿共用；head＝这段里本人头顶（prep 的人脸取样）
            x["crop"], _, path = planck.zoom_frame(W, H, x["scale"], band, rows, ar.get("tags"), x["at"], x["dur"],
                                                   x.get("frame", "face"))
            x["zoom_path"] = path  # 人前后挪时裁框慢慢跟着摇；剪映草稿里只放静态中位取景（关键帧没在剪映里测过）
            crop = x["crop"] if not path else x["crop"][:1] + (planck.zoom_y_expr(path, fps),) + x["crop"][2:]
            nf = cook(ar["path"], x["at"], x["dur"], W, H, fps, p, zoom=x["scale"], crop=crop, **bk)
        else:
            c = clips[x["clip"]]
            nf = cook(c["media"], x["in"], x["dur"], W, H, fps, p, crop_bottom=x["crop_bottom"],
                      same_shape=(c["h"] > c["w"]) == (H > W), **bk)
        layer.append({"src": p, "at": st / fps, "dur": min(nf, total_f - st) / fps})
        if band:  # 剪映草稿「原字幕带」轨用：这段小片下沿那一条（暗底＋原字幕），和成片一模一样
            x["band_clip"], x["band_len"] = os.path.join(vd, f"band{k:02d}.mp4"), max(nf / fps, x["dur"])
            run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", p, "-vf", f"crop={W}:{H - band}:0:{band}",
                 "-c:v", "libx264", "-crf", "18", "-preset", "fast", x["band_clip"]])
    # 画面：口播打底，每段小片按时间盖上去（ffmpeg overlay）。不用 auto-editor 多轨：没有授权时多素材渲染被限到
    # 720×576 以内（实测 1280×720 的口播被缩成 720×404，12-04 评测才发现）。声音不经过合成，直接取口播原声。
    stage = os.path.join(vd, "stage.mp4")
    ins, fc, prev = ["-i", ar["path"]], [], "0:v"
    for k, L in enumerate(layer, 1):
        ins += ["-i", L["src"]]
        fc.append(f"[{k}:v]setpts=PTS-STARTPTS+{L['at']:.4f}/TB[l{k}]")
        fc.append(f"[{prev}][l{k}]overlay=0:0:eof_action=pass:enable='between(t,{L['at']:.4f},"
                  f"{L['at'] + L['dur'] - 0.5 / fps:.4f})'[v{k}]")
        prev = f"v{k}"
    fc.append(f"[{prev}]format=yuv420p[v]")
    r = run(["ffmpeg", "-nostdin", "-y", "-v", "error"] + ins + ["-filter_complex", ";".join(fc), "-map", "[v]", "-an",
             "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-r", str(fps), "-t", f"{ar['dur']:.3f}",
             "-movflags", "+faststart", stage])
    if r.returncode or not os.path.exists(stage):
        die("画面合成失败：" + r.stderr.strip()[-200:], "这一版出不了", "把报错告诉我")
    if (probe(stage).get("w"), probe(stage).get("h")) != (W, H):
        die(f"成片尺寸不是 {W}×{H}", "画质会变差", "把报错告诉我")
    mix = import_shared("mixlib")
    voice = os.path.join(vd, "voice.wav")
    run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", ar["path"], "-vn", "-c:a", "pcm_s16le", "-ar", "48000", voice])
    audio_info, bgm_track, mixed = {}, None, voice
    if plan.get("bgm"):
        ranges = mix.speech_ranges(ar["words"])
        mixed = os.path.join(vd, "mix.wav")
        audio_info = mix.duck_mix(voice, plan["bgm"]["file"], ranges, mixed, under_db=mix.BGM_UNDER_DB)
        und = audio_info.get("under_measured_db")
        if und is not None and not mix.BGM_UNDER_OK[0] <= und <= mix.BGM_UNDER_OK[1]:  # 没落进 10.5–14 dB：差多少补多少，再混一次（只补一次）
            first = und
            audio_info = mix.duck_mix(voice, plan["bgm"]["file"], ranges, mixed, under_db=mix.BGM_UNDER_DB + (und + mix.BGM_UNDER_DB))
            audio_info["first_try_under_db"] = first
        bgm_track = audio_info.get("bgm_track")
    final_a = os.path.join(vd, "final_audio.m4a")
    audio_info["final"] = mix.normalize(mixed, final_a, TARGET_I, TARGET_TP)
    final = os.path.join(work, f"final_v{n}.mp4")
    r = run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", stage, "-i", final_a, "-map", "0:v", "-map", "1:a",
             "-c:v", "copy", "-c:a", "copy", "-shortest", "-movflags", "+faststart", final])
    if r.returncode:
        die(f"合成声音失败：{r.stderr.strip()[-160:]}", "这一版出不了", "把报错告诉我")
    dump(audio_info, os.path.join(vd, "audio.json"))
    # 字幕、EDL、剪映草稿
    chunks = planck.sub_chunks(ar["words"], ar["sentences"])
    open(os.path.join(work, f"final_v{n}.srt"), "w", encoding="utf-8").write(planck.srt(chunks))
    ev_main = [{"src": ar["path"], "in": 0.0, "at": 0.0, "dur": ar["dur"], "av": "AA/V"}]
    ev_b = [{"src": clips[x["clip"]]["media"] if x["kind"] == "broll" else ar["path"],
             "in": x.get("in", x["at"]), "at": x["at"], "dur": x["dur"]} for x in res["items"]]
    open(os.path.join(vd, "track1-koubo.edl"), "w").write(planck.edl(f"koubo v{n}", ev_main, fps))
    open(os.path.join(vd, "track2-broll.edl"), "w").write(planck.edl(f"broll v{n}", ev_b, fps))
    name = name or plan.get("name") or os.path.splitext(os.path.basename(ar["path"]))[0]
    dr = jydraft.Draft(name, W, H, fps)
    t_main, t_b = dr.track("video", "口播"), dr.track("video", "B-roll")
    t_band = dr.track("video", "原字幕带（原字幕叠在画面最下沿）") if band else None  # 叠在 B-roll 上面
    t_bgm = dr.track("audio", "BGM")
    t_sub = None if band else dr.track("text", "字幕")  # 原片自带烧录字幕：不加识别字幕轨，免得两层字幕
    dr.add_video(t_main, ar["path"], 0, ar["dur"], 0, ar["dur"], W, H, volume=1.0)
    for x in res["items"]:
        if x["kind"] == "broll":
            c = clips[x["clip"]]  # 剪映里用放大＋移位得到和成片同样的取景（planck.jy_place）
            cover = (c["h"] > c["w"]) == (H > W) and bool(x["crop_bottom"] or band)  # 与 cook 的铺满/放进规则一致
            sc, y = planck.jy_place(W, H, H, c["w"], c["h"], x["crop_bottom"], cover)
            dr.add_video(t_b, c["media"], x["at"], x["dur"], x["in"], c["dur"], c["w"], c["h"], volume=0.0, scale=sc, y=y)
        else:
            cy = x["crop"][1]
            dr.add_video(t_b, ar["path"], x["at"], x["dur"], x["at"], ar["dur"], W, H, volume=0.0, scale=x["scale"],
                         y=planck.jy_zoom_y(H, cy, x["scale"]))
        if band and os.path.isfile(x.get("band_clip", "")):  # W×(H-band) 的一条，剪映默认放正中，下移 band/H 贴到底
            dr.add_video(t_band, x["band_clip"], x["at"], x["dur"], 0.0, x["band_len"], W, H - band, volume=0.0,
                         y=-round(band / H, 4))
    if bgm_track:  # 压低过的 BGM 转成 16 位 m4a 再进草稿（32 位浮点 wav 剪映认不认没测过）
        bgm_m4a = os.path.join(vd, "bgm_ducked.m4a")
        run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", bgm_track, "-c:a", "aac", "-b:a", "192k", bgm_m4a])
        dr.add_audio(t_bgm, bgm_m4a, 0, ar["dur"], 0, ar["dur"], volume=1.0)
    for c in chunks if t_sub else []:
        dr.add_text(t_sub, c["text"], c["s"], c["e"] - c["s"])  # 不强加最短时长，免得和下一条重叠
    os.makedirs(os.path.join(work, "drafts"), exist_ok=True)
    draft = dr.save(os.path.join(work, "drafts"), f"{name}-v{n}")
    check_inputs(work)
    rep = verify(work, n, quiet=True)
    print(json.dumps({"version": n, "final": final, "draft": draft, "g": rep["summary"]}, ensure_ascii=False))
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("prep")
    a.add_argument("aroll")
    a.add_argument("footage", nargs="+")
    a.add_argument("--out", required=True)
    a.add_argument("--words")
    a.add_argument("--ranges")
    a.add_argument("--sources")
    sp.add_parser("check").add_argument("work")
    r = sp.add_parser("render")
    r.add_argument("work")
    r.add_argument("--name")
    v = sp.add_parser("verify")
    v.add_argument("work")
    v.add_argument("--version", type=int)
    o = ap.parse_args()
    if o.cmd == "prep":
        prep(o.aroll, o.footage, o.out, o.words, o.ranges, o.sources)
    elif o.cmd == "check":
        sys.exit(0 if check(o.work)["pass"] else 1)
    elif o.cmd == "render":
        render(o.work, o.name)
    else:
        verify(o.work, o.version)


if __name__ == "__main__":
    import oscompat  # Windows 默认 GBK：没开 UTF-8 模式就带 -X utf8 重跑自己
    oscompat.ensure_utf8(__file__)
    main()
