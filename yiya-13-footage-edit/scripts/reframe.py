#!/usr/bin/env python3
"""竖屏取景与烧字（yiya-13-footage-edit 路线 A 的执行层）。只用 Python 标准库＋ffmpeg＋macOS 自带 osascript（Windows 上换成自带的 PowerShell，见 winvision.py）。

- 切镜头：ffmpeg scdet。
- 找人脸：osascript 调 Apple Vision（VNDetectFaceRectanglesRequest），零安装；一次进程里批量处理多帧。
- 谁在说话：两个人框不下（左右分屏）时按两张脸内侧中线分两格，取景框不越格；谁在说话先按声音（hlspeaker：逐字音高分两类，
  再和两张脸的嘴部帧差对上号），分不开才退回嘴部帧差（前后都看的 Viterbi）；在新说话人第一个字前 0.1 秒切过去，短插话不切。
- 镜头内跟随：脸的中心偏离当前取景中心超过取景宽度 25%，且连续两次取样都偏，才挪机位（防抖）。
- 没有脸或脸太小（录屏、PPT、小窗）：不裁，做「卡片式」——整画面放中间，背后是同一画面的模糊放大。
- 字幕和标题：osascript 用系统字体（苹方，没有就冬青黑）画成透明 PNG，再由 ffmpeg overlay（本机 ffmpeg 没有 drawtext/subtitles）。
⚪ 机制借鉴：OpenShorts（MIT）的安全区＋确认帧防抖与嘴部帧差判说话人、clipify（MIT）的 ffmpeg 嘴部帧差、
Subcast（AGPL-3.0，只学机制、未抄代码）的卡片式竖屏。代码全部自写。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile

import hlspeaker as sp_

MIN_FACE_H = 0.20      # 脸高不到可用画面高度的 20%：裁出来人很小、信息都在画面别处 → 卡片式（模型可在 picks.json 改）
DEAD_ZONE = 0.25       # 脸偏离取景中心超过取景宽度的 25% 才考虑挪
CONFIRM = 2            # 连续几次取样都偏才挪
SAMPLE_EVERY = 2.0     # 镜头内每 2 秒取一帧找脸
ENERGY_STEP = 0.25     # 嘴部帧差按 0.25 秒分桶
SCDET_TH = 12
FIT_FACE = 0.55        # 脸宽超过竖屏取景框宽度的 55% → 放宽取景（fit）
FIT_TARGET = 0.60      # 放宽后脸宽约占画面宽度的 60%（再宽就会带进分屏另一个人）
FORCE_FACE_MAX = 0.90  # picks.json 指定 layout:"face" 时，脸宽不超过取景框 90% 才照办铺满裁切；再宽硬裁会切掉脸，只能放宽
FIT_SHIFT_MAX = 0.30   # 放宽取景时脸靠原片边缘：允许把画面横移最多取景宽的 30%（露出的一边是模糊背景），让脸回到中间、躲开右侧按钮区
STATIC_TH = 0.15       # 帧差中位数（0–255 灰度均值）低于它算「画面几乎不动」：实测访谈章节卡 0.01–0.05，说话的人 0.36–1.2
CARD_LOOK = 12.0       # 开头过场卡最多往后看几秒
CARD_FACE_H = 0.33     # 过场卡判断里「有人」要脸高 ≥ 可用画面高 33%：章节卡角落小头像实测 26%，说话的人 59%

FONTS = ["PingFangSC-Semibold", "HiraginoSansGB-W6", "STHeitiSC-Medium"]  # 苹方 → 冬青黑 → 华文黑体

FACES_JS = r"""
ObjC.import('Vision'); ObjC.import('Foundation');
function run(argv){
  var res=[];
  for (var k=0;k<argv.length;k++){
    var url=$.NSURL.fileURLWithPath(argv[k]);
    var req=$.VNDetectFaceRectanglesRequest.alloc.init;
    var h=$.VNImageRequestHandler.alloc.initWithURLOptions(url,$({}));
    var err=Ref(); h.performRequestsError($([req]),err);
    var r=req.results, out=[];
    if (r) for (var i=0;i<r.count;i++){var o=r.objectAtIndex(i); var b=o.boundingBox;
      out.push([b.origin.x,b.origin.y,b.size.width,b.size.height,o.confidence]);}
    res.push(out);
  }
  return JSON.stringify(res);
}
"""

TEXT_JS = r"""
ObjC.import('AppKit'); ObjC.import('Foundation');
function run(argv){
  var spec=JSON.parse($.NSString.stringWithContentsOfFileEncodingError(argv[0],$.NSUTF8StringEncoding,null).js);
  var used='';
  spec.forEach(function(s){
    var W=s.w,H=s.h;
    var rep=$.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(null,W,H,8,4,true,false,'NSDeviceRGBColorSpace',0,0);
    var ctx=$.NSGraphicsContext.graphicsContextWithBitmapImageRep(rep);
    $.NSGraphicsContext.saveGraphicsState; $.NSGraphicsContext.setCurrentContext(ctx);
    if (s.text){
      var size=s.size, font=null, str=$.NSString.alloc.initWithUTF8String(s.text), fill, para, attrs, sz;
      para=$.NSMutableParagraphStyle.alloc.init; para.alignment=1;
      fill=$.NSColor.colorWithSRGBRedGreenBlueAlpha(s.color[0],s.color[1],s.color[2],1);
      while (true){
        font=null;
        for (var i=0;i<s.fonts.length && !font;i++){ var f=$.NSFont.fontWithNameSize(s.fonts[i],size); if (f && !f.isNil()) font=f; }
        if (!font) font=$.NSFont.boldSystemFontOfSize(size);
        attrs=$.NSDictionary.dictionaryWithObjectsForKeys($([font,para,fill]),$(['NSFont','NSParagraphStyle','NSColor']));
        sz=str.sizeWithAttributes(attrs);
        if (sz.width<=W*0.92 || size<=24) break; size=size-4;
      }
      used=font.fontName.js;
      var r=$.NSMakeRect(0,(H-sz.height)/2,W,sz.height);
      if (s.box>0){ var bw=Math.min(W,sz.width+size*0.9), bh=sz.height+size*0.4;
        $.NSColor.colorWithSRGBRedGreenBlueAlpha(0,0,0,s.box).setFill;
        $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect((W-bw)/2,(H-bh)/2,bw,bh),size*0.25,size*0.25).fill; }
      if (s.stroke>0){
        var a2=$.NSDictionary.dictionaryWithObjectsForKeys($([font,para,$.NSColor.blackColor,$(s.stroke)]),
          $(['NSFont','NSParagraphStyle','NSStrokeColor','NSStrokeWidth']));
        str.drawInRectWithAttributes(r,a2);
      }
      str.drawInRectWithAttributes(r,attrs);
    }
    $.NSGraphicsContext.restoreGraphicsState;
    rep.representationUsingTypeProperties(4,$({})).writeToFileAtomically(s.out,true);
  });
  return used;
}
"""

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def osa(js, args, timeout=600):
    """跑一段 JXA。返回 (stdout, 错误)；osascript 不在（非 Mac）时返回错误，不抛。
    Windows 上转给 winvision.py，用 Windows 自带的人脸、文字识别和画图做同样的事，输出格式一样。"""
    if os.name == "nt":
        import winvision
        return winvision.run(js, args, timeout)
    if not shutil.which("osascript"):
        return None, "本机没有 osascript（不是 Mac）"
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(js)
        p = f.name
    try:
        r = run(["osascript", "-l", "JavaScript", p] + list(args), timeout=timeout)
    finally:
        os.remove(p)
    if r.returncode:
        return None, (r.stderr or r.stdout).strip()[-200:]
    return r.stdout.strip(), None


# ---------- 切镜头 ----------
def shots(src, s, e, threshold=SCDET_TH):
    """[s, e] 内的镜头切点（绝对秒）。返回 [[a, b], ...] 覆盖整段。"""
    r = run(FF[:3] + ["-ss", f"{s:.3f}", "-t", f"{e - s:.3f}", "-i", src, "-an", "-vf",
                       f"scale=320:-2,scdet=threshold={threshold},metadata=print:file=-", "-f", "null", "-"])
    cuts = sorted({round(s + float(x), 3) for x in re.findall(r"lavfi\.scd\.time=([\d.]+)", r.stdout)})
    cuts = [c for c in cuts if s + 0.3 < c < e - 0.3]
    edges = [s] + cuts + [e]
    out = [[edges[i], edges[i + 1]] for i in range(len(edges) - 1)]
    merged = []  # 太短的镜头（<0.5 秒，多半是转场闪白）并到前一个
    for a, b in out:
        if merged and b - a < 0.5:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    return merged


# ---------- 人脸 ----------
def sample_times(a, b):
    d = b - a
    n = max(2, int(d // SAMPLE_EVERY) + 1)
    return [round(a + d * (k + 0.5) / n, 3) for k in range(n)]


def grab_frames(src, times, tmp):
    paths = []
    for i, t in enumerate(times):
        p = os.path.join(tmp, f"f{i:04d}.jpg")
        run(FF + ["-ss", f"{t:.3f}", "-i", src, "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", p])
        paths.append(p if os.path.exists(p) else None)
    return paths


def detect_faces(paths):
    """返回每帧的人脸框列表（归一化，左上角原点：x, y, w, h），失败的帧给 None。"""
    ok = [p for p in paths if p]
    if not ok:
        return [None] * len(paths), "没截到帧"
    out, err = osa(FACES_JS, ok)
    if err:
        return [None] * len(paths), f"Apple Vision 人脸检测没跑起来：{err}"
    res = iter(json.loads(out))
    faces = []
    for p in paths:
        if not p:
            faces.append(None)
            continue
        boxes = [[x, 1 - y - h, w, h] for x, y, w, h, c in next(res) if c >= 0.5]  # Vision 原点在左下
        faces.append(boxes)
    return faces, None


def usable(boxes, eb):
    """去掉中心落在被遮掉的底部区域里的脸（原片烧好的字幕条、章节条）；大特写下巴伸进遮挡区的，把框截到可用区。"""
    lim = 1 - eb
    out = []
    for x, y, w, h in boxes or []:
        if y + h / 2 < lim:
            out.append([x, y, w, min(h, lim - y)])
    return out


# ---------- 说话人 ----------
def _roi_energy(src, a, b, rois, step, tmp):
    """每个区域的帧差能量（crop→gray→tblend difference→signalstats），各写一个文件，按 step 秒分桶取平均。"""
    n = len(rois)
    graph = (f"[0:v]split={n}" + "".join(f"[s{i}]" for i in range(n)) + ";") if n > 1 else ""
    parts, maps, files = [], [], []
    for i, (rw, rh, rx, ry) in enumerate(rois):
        f = os.path.join(tmp, f"roi{i}.txt")
        files.append(f)
        inp = f"[s{i}]" if n > 1 else "[0:v]"
        parts.append(f"{inp}crop={rw}:{rh}:{rx}:{ry},format=gray,tblend=all_mode=difference,signalstats,"
                     f"metadata=print:key=lavfi.signalstats.YAVG:file={f}[o{i}]")
        maps += ["-map", f"[o{i}]", "-f", "null", "-"]
    run(FF[:3] + ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", src, "-an", "-filter_complex", graph + ";".join(parts)] + maps)
    nb = max(1, int((b - a) / step + 0.999))
    out = []
    for f in files:
        acc = [[] for _ in range(nb)]
        t = 0.0
        for line in (open(f).read().splitlines() if os.path.exists(f) else []):
            m = re.search(r"pts_time:([\d.]+)", line)
            if m:
                t = float(m.group(1))
            m = re.search(r"YAVG=([\d.]+)", line)
            if m:
                acc[min(nb - 1, int(t / step))].append(float(m.group(1)))
        out.append([(sum(x) / len(x)) if x else 0.0 for x in acc])
    return out


def mouth_motion(src, a, b, boxes, iw, ih, step=0.5):
    """每张脸的「说话能量」：嘴部帧差 ÷（眼部帧差＋0.3）。点头、晃身子时嘴和眼一起动，比值不变；只有嘴动时比值才高。
    返回 [[桶0, 桶1…], …]（每张脸一行）。"""
    rois = []
    for x, y, w, h in boxes:
        for top, hh in ((0.62, 0.35), (0.22, 0.22)):  # 嘴部、眼部
            rw, rh = max(8, int(w * iw * 0.6)), max(8, int(h * ih * hh))
            rx, ry = int((x + w * 0.2) * iw), int((y + h * top) * ih)
            rois.append((rw, rh, max(0, min(rx, iw - rw)), max(0, min(ry, ih - rh))))
    tmp = tempfile.mkdtemp(prefix="mouth-")
    try:
        e = _roi_energy(src, a, b, rois, step, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return [[m / (y + 0.3) for m, y in zip(e[2 * i], e[2 * i + 1])] for i in range(len(boxes))]


# ---------- 取景计划 ----------
def crop_size(iw, uh, aspect):
    """aspect = 宽/高（9:16 = 0.5625，3:4 = 0.75）。取景框高 = 可用高度，宽按比例；原片不够宽就按宽算。"""
    cw = int(uh * aspect) // 2 * 2
    ch = uh // 2 * 2
    if cw > iw:
        cw = iw // 2 * 2
        ch = int(cw / aspect) // 2 * 2
    return cw, ch


def clamp_x(cx, cw, iw, lo=0, hi=None):
    """取景框左沿：以 cx 为中心，夹在 [lo, hi-cw] 里（默认整张原片）。"""
    hi = iw if hi is None else hi
    return int(max(lo, min(hi - cw, cx - cw / 2))) // 2 * 2


def follow(centers, cw):
    """镜头内跟随：返回每个取样点的取景中心（像素）。重三脚架：死区＋连续确认才挪。"""
    pos, out, off = None, [], 0
    for c in centers:
        if c is None:
            out.append(pos)
            continue
        if pos is None:
            pos = c
        elif abs(c - pos) > DEAD_ZONE * cw:
            off += 1
            if off >= CONFIRM:
                pos, off = c, 0
        else:
            off = 0
        out.append(pos)
    first = next((p for p in out if p is not None), None)
    return [p if p is not None else first for p in out]


def content_box(src, a, b, iw, uh):
    """录屏常见：中间一块手机画面，两边是黑边。用 ffmpeg cropdetect 找有内容的区域 [x, y, w, h]；找不到返回 None。"""
    r = run(FF[:3] + ["-ss", f"{a:.3f}", "-t", f"{min(b - a, 20):.3f}", "-i", src, "-an", "-vf",
                      f"crop={iw}:{uh}:0:0,cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"])
    hits = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r.stderr)
    if not hits:
        return None
    w, h, x, y = (int(v) for v in hits[-1])
    return [x, y, w, h] if w > 0 and h > 0 else None


def U(a, b, x, who=None, fl=None, fr=None):
    """取景单元：[起, 止, 原片取景左沿, 前景左沿（画面宽的比例，place() 填）, 对着谁（分屏 0 左 1 右）, 脸左右沿在取景框里的比例]"""
    return [a, b, x, None, who, fl, fr]


def card(src, a, b, iw, ih, eb, samples, why, cw, ch):
    """没有脸：不裁人。有黑边就只取有内容的那块放大（信息不丢、字更大），否则整画面放中间；背后都是模糊放大的同一画面。"""
    uh = int(ih * (1 - eb)) // 2 * 2
    box = content_box(src, a, b, iw, uh)
    if box and box[2] * box[3] < 0.85 * iw * uh:
        x, y, w, h = box
        return {"layout": "fit", "units": [U(a, b, x)], "samples": samples, "crop": [w, h, y, None],
                "why": why + f"；去掉黑边只放有内容的区域（{w}×{h}）"}
    return {"layout": "card", "units": [U(a, b, None)], "samples": samples, "why": why, "crop": [cw, ch]}


def _cached(cache, key, fn):
    if cache is None:
        return fn()
    if key not in cache:
        cache[key] = fn()
    return cache[key]


def shot_faces(src, a, b, eb, tmp, cache=None):
    """镜头内取样帧的人脸（缓存：同一镜头换平台比例重算取景时不再跑 Vision）。返回 (时刻, 人脸, 错误)。"""
    def go():
        times = sample_times(a, b)
        faces, err = detect_faces(grab_frames(src, times, tmp))
        return times, [usable(f, eb) if f is not None else None for f in faces], err
    return _cached(cache, ("faces", round(a, 3), round(b, 3), eb), go)


def split_shot(src, a, b, iw, ih, cw, ch, ref, force, cache, speech):
    """两个人框不下（多为左右分屏）：按两张脸内侧中线分左右两格，取景框不越过说话人那一格（不带进另一个人、不露边）；
    谁在说话按声音（hlspeaker），声音分不开退回嘴部帧差 Viterbi。返回取景计划。"""
    L, R = ref
    mid = ((L[0] + L[2]) + R[0]) / 2 * iw
    if abs(mid - iw / 2) < 0.06 * iw:
        mid = iw / 2
    panes = [(0, mid), (mid, iw)]
    fws = [z[2] * iw for z in ref]
    fit = max(fws) > FIT_FACE * cw and not (force == "face" and max(fws) <= FORCE_FACE_MAX * cw)
    ccw = int(min(min(p[1] - p[0] for p in panes), max(fws) / FIT_TARGET)) // 2 * 2 if fit else cw
    xs = []
    for (lo, hi), z in zip(panes, ref):
        c = (z[0] + z[2] / 2) * iw
        xs.append(clamp_x(c, ccw, iw, lo, hi) if hi - lo >= ccw else clamp_x(c, ccw, iw))
    st = ENERGY_STEP
    energy = _cached(cache, ("energy", round(a, 3), round(b, 3)), lambda: mouth_motion(src, a, b, ref, iw, ih, step=st))
    share = [r / (l + r + 1e-6) for l, r in zip(energy[0], energy[1])] if energy and energy[0] else []
    words = [w for w in (speech or {}).get("words", []) if a - 0.05 <= (w[0] + w[1]) / 2 <= b]
    ev = [(w[2], share[min(len(share) - 1, int(((w[0] + w[1]) / 2 - a) / st))]) for w in words if share]
    vmap = (speech or {}).get("map")
    if vmap and words:
        seq = sp_.runs([(w[0], w[1]) for w in words], [vmap[w[2]] for w in words])
        src_why = f"按声音判断谁在说话（两人音高差 {speech.get('sep')} 个半音）"
    else:
        path = sp_.viterbi(share, st) or [0]
        seq = sp_.runs([(a + k * st, a + (k + 1) * st) for k in range(len(path))], path, short=1.0)
        src_why = "按嘴部动作判断谁在说话（" + ((speech or {}).get("why") or "没有声音判断") + "）"
    units = []
    for i, (rs, _, who) in enumerate(seq):
        t0 = a if i == 0 else min(b, max(seq[i - 1][1], rs - sp_.LEAD_IN))
        if units:
            units[-1][1] = t0
        units.append(U(t0, b, xs[who], who, (ref[who][0] * iw - xs[who]) / ccw, ((ref[who][0] + ref[who][2]) * iw - xs[who]) / ccw))
    units = [u for u in units if u[1] - u[0] > 1e-3] or [U(a, b, xs[0], 0)]
    units[0][0], units[-1][1] = a, b
    expect = [[s, e, w] for s, e, w in seq] if vmap and words else None
    why = f"两个人框不下：分左右两格，{src_why}，{len(units)} 段"
    fyc = sum(z[1] + z[3] / 2 for z in ref) / 2 * ih / ch
    out = {"layout": "fit" if fit else "face", "units": units, "evidence": ev, "expect": expect, "mid": mid, "panes": panes,
           "crop": [ccw, ch, 0, fyc] if fit else [cw, ch], "why": why + ("；特写，放宽取景、上下补背景" if fit else "")}
    if force == "face" and fit:
        out["why"] += "；指定的 face 做不到（脸比取景框宽，硬裁会切脸）"
    return out


def plan_shot(src, a, b, iw, ih, eb, aspect, force=None, tmp=None, cache=None, speech=None):
    """一个镜头的取景：返回 {"layout": face|fit|card, "units": [U, ...], "samples": [...], "why": ...}"""
    uh = int(ih * (1 - eb))
    cw, ch = crop_size(iw, uh, aspect)
    times, faces, err = shot_faces(src, a, b, eb, tmp, cache)
    samples = [{"t": t, "faces": f} for t, f in zip(times, faces)]
    with_face = [f for f in faces if f]
    big = [max(f, key=lambda z: z[3]) for f in with_face]
    tall = (sorted(x[3] for x in big)[len(big) // 2] * ih / uh) if big else 0.0
    if force == "card" or (force != "face" and (err or len(with_face) < len(faces) / 2 or tall < MIN_FACE_H)):
        why = err or ("指定卡片式" if force == "card" else
                      "大部分取样帧没有脸" if len(with_face) < len(faces) / 2 else f"脸太小（高约 {tall:.0%}）")
        return card(src, a, b, iw, ih, eb, samples, why, cw, ch)
    if not with_face:
        return card(src, a, b, iw, ih, eb, samples, "没找到脸", cw, ch)
    if max(len(f) for f in with_face) >= 2:
        ref = sorted(sorted(max(with_face, key=len), key=lambda z: -z[3])[:2], key=lambda z: z[0])
        xs = [z[0] * iw for z in ref] + [(z[0] + z[2]) * iw for z in ref]
        if max(xs) - min(xs) > cw * 0.92:
            return dict(split_shot(src, a, b, iw, ih, cw, ch, ref, force, cache, speech), samples=samples)
        units = [U(a, b, clamp_x((max(xs) + min(xs)) / 2, cw, iw))]
        why = "两个人都框得下"
    else:
        centers = [((max(f, key=lambda z: z[3])[0] + max(f, key=lambda z: z[3])[2] / 2) * iw) if f else None for f in faces]
        units = []
        for t, p in zip(times, follow(centers, cw)):
            x = clamp_x(p, cw, iw)
            if units and units[-1][2] == x:
                continue
            if units:
                units[-1][1] = t
            units.append(U(a if not units else t, b, x))
        why = "单人居中" + (f"，跟随挪了 {len(units) - 1} 次" if len(units) > 1 else "")
    units[0][0], units[-1][1] = a, b
    merged = []  # 不到 1 秒的机位并进前一个（防闪）
    for u in units:
        if merged and (u[1] - u[0] < 1.0 or merged[-1][1] - merged[-1][0] < 1.0):
            merged[-1][1] = u[1]
        else:
            merged.append(u)
    units = merged
    bigf = [max(f, key=lambda z: z[3]) for f in with_face]
    fws = sorted(z[2] * iw for z in bigf)
    fw = fws[len(fws) // 2]
    forced_ok = force == "face" and fw <= FORCE_FACE_MAX * cw
    if fw > FIT_FACE * cw and force == "face" and not forced_ok:
        why += "；指定的 face 做不到（脸比取景框宽，硬裁会切脸）"
    if fw > FIT_FACE * cw and not forced_ok:  # 特写：脸比竖屏取景框的一半还宽，硬裁会切掉半张脸 → 放宽取景、上下补背景
        ccw = min(iw, int(fw / FIT_TARGET) // 2 * 2)
        fxs = sorted(z[0] * iw for z in bigf)
        fx = fxs[len(fxs) // 2]
        for u in units:  # 取景框不越出原片（不露边）；脸贴边时由 place() 统一缩一点前景、整条片子宽度一致
            u[2] = clamp_x(u[2] + cw / 2, ccw, iw)
            u[5], u[6] = (fx - u[2]) / ccw, (fx + fw - u[2]) / ccw
        fys = sorted((z[1] + z[3] / 2) * ih for z in bigf)
        return {"layout": "fit", "units": units, "samples": samples, "crop": [ccw, ch, 0, fys[len(fys) // 2] / ch],
                "why": why + f"；特写（脸宽约取景框的 {fw / cw:.0%}），放宽取景、上下补背景"}
    fbs = sorted((z[1] + z[3]) * ih / ch for z in bigf)
    if force != "face" and fbs[len(fbs) // 2] > 0.75:  # 铺满裁切时脸的位置没法上移：脸太靠下会被平台底部文案挡住 → 整画面
        return card(src, a, b, iw, ih, eb, samples, f"脸在画面太靠下（下沿约 {fbs[len(fbs) // 2]:.0%}），裁出来会被底部文案挡住", cw, ch)
    if forced_ok and fw > FIT_FACE * cw:
        why += f"；按 picks.json 指定铺满裁切（脸宽约取景框的 {fw / cw:.0%}，两侧会贴边）"
    return {"layout": "face", "units": units, "samples": samples, "why": why, "crop": [cw, ch]}


R_LIM = 0.86   # 放宽取景时脸右沿不超过画面宽 86%（右侧 12% 是点赞评论按钮，再留 2%）
K_MIN = 0.80   # 左移也躲不开按钮区时，前景最多缩到画面宽的 80%
FIT_TIGHT = 0.82  # 统一取景宽度时，脸最多占取景框宽的 82%（再紧会切到耳朵）
MAX_UP = 1.5   # 人像前景最多放大 1.5 倍：720p 原片放大到 1.9 倍偏糊（2026-12-04 第三轮盲评「特写是放大的，偏糊」）


def _median(v):
    v = sorted(v)
    return v[len(v) // 2]


def as_fit(sp, iw, ih, out_w):
    """铺满裁切（face）要放大超过 MAX_UP 倍时改成放宽取景：记下脸的左右沿和高度位置，交给 place() 统一取景。"""
    cw, ch = sp["crop"][:2]
    up = out_w / cw
    fs = [max(s_["faces"], key=lambda z: z[3]) for s_ in sp.get("samples", []) if s_["faces"]]
    if up <= MAX_UP + 1e-6 or not fs:
        return
    fx, fw = _median([z[0] * iw for z in fs]), _median([z[2] * iw for z in fs])
    sp["layout"], sp["crop"] = "fit", [cw, ch, 0, _median([(z[1] + z[3] / 2) * ih for z in fs]) / ch]
    for u in sp["units"]:
        u[5], u[6] = (fx - u[2]) / cw, (fx + fw - u[2]) / cw
    sp["why"] += f"；铺满竖屏要放大 {up:.1f} 倍会糊，改成放宽取景（最多放大 {MAX_UP} 倍）"


def place(plans, iw=None, out_w=1080, ih=None):
    """放宽取景的统一（画框不跳、不糊、居中）：
    1. 放大上限：人像前景最多放大 MAX_UP 倍。取景宽度 = min(画面宽 / MAX_UP, 分屏一格宽, 原片宽)，整条片子的人像镜头都用它、
       以脸为中心（不越格、不越原片）；脸在这个宽度里会占到 82% 以上的镜头保留原宽度。铺满裁切要放大超过上限的改成放宽取景。
    2. 前景宽 = 取景宽 × min(MAX_UP, 画面宽/取景宽)，**水平居中**；有脸右沿会进按钮区（> 画面 86%）就整体左移刚好够，
       左移到底还不够才缩小（最多到 80%）。同一宽度的镜头用同一个左沿，画框固定不动。返回第一个放宽镜头的 k。"""
    if iw and ih:
        for sp in plans:
            if sp["layout"] == "face":
                as_fit(sp, iw, ih, out_w)
    fits = [sp for sp in plans if sp["layout"] == "fit" and any(u[5] is not None for u in sp["units"])]
    if fits and iw:
        panes = [p[1] - p[0] for sp in fits for p in (sp.get("panes") or [])]
        common = int(min([out_w / MAX_UP, iw] + panes)) // 2 * 2
        for sp in fits:
            old = sp["crop"][0]
            us = [u for u in sp["units"] if u[5] is not None]
            if old == common or any((u[6] - u[5]) * old / common > FIT_TIGHT for u in us):
                continue
            for u in us:
                lo, hi = (sp["panes"][u[4]] if sp.get("panes") and u[4] is not None else (0, iw))
                fl_px, fr_px = u[2] + u[5] * old, u[2] + u[6] * old
                u[2] = clamp_x((fl_px + fr_px) / 2, common, iw, lo, hi) if hi - lo >= common else clamp_x((fl_px + fr_px) / 2, common, iw)
                u[5], u[6] = (fl_px - u[2]) / common, (fr_px - u[2]) / common
            sp["crop"] = [common] + sp["crop"][1:]
    groups = {}
    for sp in plans:
        if sp["layout"] != "fit":
            sp["k"] = 1.0
            continue
        cw = sp["crop"][0]
        if sp not in fits:  # 录屏去黑边这类没有人脸的放宽：照旧铺满宽度（字大比略糊重要），不设放大上限
            sp["k"] = 1.0
            continue
        k = cw * min(MAX_UP, out_w / cw) / out_w
        for u in sp["units"]:
            if u[6] is not None and u[6] * k > R_LIM:  # 贴左放也躲不开按钮区：缩小
                k = min(k, max(K_MIN, R_LIM / u[6]))
        k = int(k * 1000) / 1000
        sp["k"] = k
        groups.setdefault((cw, k), []).append(sp)
    first = None
    for (cw, k), sps in groups.items():
        lf = (1 - k) / 2
        for u in (u for sp in sps for u in sp["units"]):
            if u[6] is not None:
                lf = min(lf, R_LIM - u[6] * k)
        lf = round(max(0.0, lf), 4)
        for sp in sps:
            for u in sp["units"]:
                u[3] = lf
        first = first if first is not None else k
    return first if first is not None else 1.0


def plan(src, s, e, iw, ih, eb=0.0, aspect=9 / 16, force=None, speech=None, cache=None, out_w=1080):
    """[s, e] 整段的取景计划（逐镜头）。speech：hlspeaker 的声音判断 {"words": [[起, 止, 类别]], "map", "sep", "why"}。"""
    tmp = tempfile.mkdtemp(prefix="reframe-")
    try:
        sh = _cached(cache, ("shots", round(s, 3), round(e, 3)), lambda: shots(src, s, e))
        plans = [dict(plan_shot(src, a, b, iw, ih, eb, aspect, force, tmp, cache, speech), shot=[a, b]) for a, b in sh]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    place(plans, iw, out_w, ih)
    return plans

# ---------- 开头过场卡 ----------
def motion(src, a, b, box=None):
    """[a, b] 内画面动得多不多：逐帧灰度帧差的中位数（中位数不受镜头切换那一帧影响）。box=[w, h, x, y] 只看这一块。"""
    v = sorted(x for _, x in frame_diffs(src, a, b, box))
    return v[len(v) // 2] if v else None


JUMP_MIN, JUMP_RATIO = 4.0, 5.0  # 原片自带跳剪：单帧帧差 ≥4 且是前后 10 帧中位数的 5 倍以上（实测跳剪 5–17，说话晃动 0.3–3）


def frame_diffs(src, a, b, box=None):
    """[a, b] 内逐帧灰度帧差 [(绝对秒, 值)]（160 宽）。box=[w, h, x, y] 只看这一块。"""
    crop = f"crop={box[0]}:{box[1]}:{box[2]}:{box[3]}," if box else ""
    r = run(FF[:3] + ["-ss", f"{a:.3f}", "-t", f"{max(0.2, b - a):.3f}", "-i", src, "-an", "-vf",
                      f"{crop}scale=160:-2,format=gray,tblend=all_mode=difference,signalstats,"
                      "metadata=print:key=lavfi.signalstats.YAVG:file=-", "-f", "null", "-"])
    out, t = [], None
    for line in r.stdout.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
        m = re.search(r"YAVG=([\d.]+)", line)
        if m and t is not None:
            out.append((a + t, float(m.group(1))))
    return out


def jump_cuts(diffs, cuts=(), guard=0.3):
    """原片自带的跳剪（同一镜头里剪掉了一小段，人物位置/嘴型突然一跳）：帧差尖峰，且不在镜头切点 guard 秒内。"""
    v = [x for _, x in diffs]
    out = []
    for i, (t, x) in enumerate(diffs):
        if x < JUMP_MIN or any(abs(t - c) < guard for c in cuts):
            continue
        near = v[max(0, i - 10):i] + v[i + 1:i + 11]
        if near and x >= JUMP_RATIO * max(_median(near), 0.3):
            out.append(round(t, 3))
    return out


def is_card(faces, mot, min_h):
    """一个镜头是不是过场卡／片头图卡：所有取样帧都没有够大的脸（高 ≥ min_h，归一化）且画面几乎不动。
    faces 里有 None（检测没跑起来）就不判，返回 None。小窗里的小头像（章节卡角落）不算人脸。"""
    if any(f is None for f in faces) or mot is None:
        return None
    big = any(h >= min_h for f in faces for _, _, _, h in f)
    return (not big) and mot < STATIC_TH


def opening_card(src, s, e, iw, ih, eb=0.0, look=CARD_LOOK):
    """片段开头是不是落在原片的过场卡上。是 → {"end": 卡结束的绝对秒, "why"}；不是或判断不了 → None 或 {"error"}。
    做法：开头 look 秒内切镜头，从第一个镜头起连续判（不到 1 秒的头一个碎镜头跳过）。"""
    uh = int(ih * (1 - eb)) // 2 * 2
    tmp = tempfile.mkdtemp(prefix="card-")
    end, why = None, []
    try:
        for k, (a, b) in enumerate(shots(src, s, min(e, s + look))):
            if a >= s + 3.0 and end is None:
                break
            times = [round(a + (b - a) * q, 3) for q in (0.2, 0.5, 0.8)]
            faces, err = detect_faces(grab_frames(src, times, tmp))
            if err:
                return {"error": err}
            faces = [usable(f, eb) if f is not None else None for f in faces]
            mot = motion(src, a, b, [iw, uh, 0, 0])
            card_ = is_card(faces, mot, CARD_FACE_H * uh / ih)
            if card_:
                end = b
                why.append(f"{a:.1f}–{b:.1f}s 没有人脸、画面几乎不动（帧差 {mot:.2f}）")
                continue
            if k == 0 and b - a < 1.0:
                continue
            break
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"end": round(end, 3), "why": "；".join(why)} if end is not None else None


def safe_zone(shot_plans, iw, ih, eb, out_w, out_h, band=0):
    """H6：取样帧里被选中的脸是否完整落在取景框里，且在平台界面不遮挡的安全区内
    （上 8%〔有标题角标时是标题带以下〕～下 75%、右侧 12% 留给点赞评论按钮）。返回 (通过帧数, 总帧数, 问题列表)。卡片式不计。"""
    ok, total, bad = 0, 0, []
    uh = ih * (1 - eb)
    top_lim = max(0.08 * out_h, band or 0)
    for sp in shot_plans:
        if sp["layout"] not in ("face", "fit"):
            continue
        cw, ch = sp["crop"][:2]
        k = sp.get("k", 1.0) if sp["layout"] == "fit" else 1.0
        sc = out_h / ch if sp["layout"] == "face" else out_w * k / cw
        top = 0.0 if sp["layout"] == "face" else fit_top(sp["crop"], out_w, out_h, k, band + 12 if band else None)
        for smp in sp["samples"]:
            if not smp["faces"]:
                continue
            unit = next((u for u in sp["units"] if u[0] <= smp["t"] <= u[1]), sp["units"][-1])
            x0 = unit[2]
            left = 0.0 if sp["layout"] == "face" else (unit[3] if unit[3] is not None else (1 - k) / 2) * out_w
            best = None  # 取离取景中心最近的脸（就是被框的那位）
            for fx, fy, fw, fh in smp["faces"]:
                d = abs((fx + fw / 2) * iw - (x0 + cw / 2))
                if best is None or d < best[0]:
                    best = (d, fx * iw, fy * ih, fw * iw, fh * ih)
            _, fx, fy, fw, fh = best
            total += 1
            l, r = left + (fx - x0) * sc, left + (fx + fw - x0) * sc
            t, b = top + fy * sc, top + (fy + fh) * sc
            inside = l >= left - 1 and r <= left + cw * sc + 1 and b <= top + uh * sc + 1
            safe = t >= top_lim and b <= 0.75 * out_h and r <= 0.88 * out_w
            if inside and safe:
                ok += 1
            else:
                bad.append(f"{smp['t']:.1f}s " + ("脸被裁到框外" if not inside else ("脸压到标题带" if t < top_lim else "脸落在界面遮挡区")))
    return ok, total, bad


# ---------- 渲染 ----------
def fit_top(crop, out_w, out_h, k=1.0, top_min=None):
    """放宽/卡片画面在竖屏里的上沿。有脸：把脸的中心放在画面高度 40% 处（脸不掉进底部文案区）；没脸：上下居中。
    top_min：上面有标题、角标时，前景不往上越过它（整块下移）。"""
    fg_h = crop[1] * out_w * k / crop[0]
    if len(crop) > 3 and crop[3] is not None:
        # 画面不够高时允许把上沿推出画外，最多裁掉画面上部 20%（多是头顶上方的背景）
        lo = top_min if top_min is not None else min(0.04 * out_h, -0.20 * fg_h)
        return int(max(lo, min(out_h - fg_h, 0.40 * out_h - crop[3] * fg_h)))
    return int(max(top_min or 0, (out_h - fg_h) / 2))


BG = "boxblur=32:3,eq=brightness=-0.32:saturation=0.7"  # 卡片式（录屏、PPT）的底：同一画面放大、重度模糊压暗
SOLID = "lutyuv=y=20:u=128:v=128"  # 人像放宽取景的底：近黑纯色。放大模糊的人脸当底被盲评和懂行审都点名「糊脸、马赛克」


def video_filter(layout, x, iw, ih, eb, out_w, out_h, crop, k=1.0, lf=None, top_min=None):
    """单个取景单元的画面滤镜：face = 裁切后放大；fit = 放宽取景（前景宽 k 倍、左沿 lf）；card = 整画面放中间；后两者背后是压暗的模糊底。"""
    uh = int(ih * (1 - eb)) // 2 * 2
    base = f"crop={iw}:{uh}:0:0," if eb > 0 else ""
    if layout == "face":
        cw, ch = crop[0], crop[1]
        return f"{base}crop={cw}:{ch}:{x}:0,scale={out_w}:{out_h}:flags=lanczos,setsar=1"
    fgw, left = out_w, 0
    if layout == "fit":
        cw, ch = crop[0], crop[1]
        fgw = int(out_w * k) // 2 * 2
        left = int(round((lf if lf is not None else (1 - k) / 2) * out_w))
        base += f"crop={cw}:{ch}:{max(0, min(iw - cw, x))}:{crop[2] if len(crop) > 2 else 0},"
        top = str(fit_top(crop, out_w, out_h, k, top_min))
    else:
        top = f"max({int(top_min or 0)}\\,(H-h)/2)"
    bg = SOLID if layout == "fit" else BG
    return (f"{base}split[a][b];[a]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h},"
            f"{bg}[bg];[b]scale={fgw}:-2:flags=lanczos[fg];[bg][fg]overlay={left}:{top},setsar=1")


def join_graph(lens, joins, fps):
    """拼接滤镜：lens = 每段帧数；joins = {段号: ("fade"|"gap", 秒)}，在这段之前加过渡。
    fade：前一段最后一帧定住、和这一段开头叠化（不加时长，声画不错位）；gap：两段之间加一小段停顿（前段定格叠化到后段首帧）。
    返回 (filter_complex, 输出标签)。"""
    parts = [f"[{i}:v]settb=AVTB,setpts=PTS-STARTPTS[v{i}]" for i in range(len(lens))]
    cur, t = "[v0]", lens[0] / fps
    for i in range(1, len(lens)):
        kind, d = joins.get(i, (None, 0))
        d = round(d * fps) / fps
        if i > 1:  # 上一步 xfade 的输出要重新定帧率和时基，否则下一次 tpad 不生效（实测少了一整段）
            parts.append(f"{cur}fps={fps},settb=AVTB[n{i}]")
            cur = f"[n{i}]"
        if kind == "fade" and d > 0:
            parts.append(f"{cur}tpad=stop_mode=clone:stop_duration={d:.4f}[p{i}];"
                         f"[p{i}][v{i}]xfade=transition=fade:duration={d:.4f}:offset={t:.4f}[c{i}]")
        elif kind == "gap" and d > 0:
            parts.append(f"{cur}tpad=stop_mode=clone:stop_duration={d:.4f}[p{i}];[v{i}]tpad=start_mode=clone:start_duration={d:.4f}[q{i}];"
                         f"[p{i}][q{i}]xfade=transition=fade:duration={d:.4f}:offset={t:.4f}[c{i}]")
            t += d
        else:
            parts.append(f"{cur}[v{i}]concat=n=2:v=1:a=0[c{i}]")
        cur, t = f"[c{i}]", t + lens[i] / fps
    return ";".join(parts), cur


def render_units(src, units, out, fps, out_w, out_h, iw, ih, eb, top_min=None, joins=None):
    """units: [[a, b, layout, x, crop, k, lf, …], ...]（绝对秒）。逐单元截画面（不带声音）、按累计帧数取整防漂移，再拼接。
    joins = {单元号: ("fade"|"gap", 秒)}：没有就无损拼接；有就按 join_graph 叠化／加停顿（gap 的时长算进成片）。"""
    tmp = out + ".parts"
    os.makedirs(tmp, exist_ok=True)
    vopt = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-r", f"{fps}"]
    joins = dict(joins or {})
    acc, lst, lens, jn, pend = 0.0, [], [], {}, None  # 按成片累计时长取整帧数：段与段不连续（钩子前置）也不漂移
    try:
        for i, u in enumerate(units):
            a, b, layout, x, crop, k, lf = u[:7]
            j = joins.get(i) or pend
            if j and j[0] == "gap":
                acc += round(j[1] * fps) / fps
            nf = int(round((acc + b - a) * fps)) - int(round(acc * fps))
            acc += b - a
            if nf <= 0:
                pend = j
                continue
            pend = None
            if j and lst:
                jn[len(lst)] = j
            p = os.path.join(tmp, f"{i:04d}.mkv")
            vf = video_filter(layout, x, iw, ih, eb, out_w, out_h, crop, k, lf, top_min)
            r = run(FF + ["-ss", f"{a:.4f}", "-i", src, "-an", "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]",
                          "-frames:v", str(nf)] + vopt + [p])
            if r.returncode:
                raise RuntimeError(f"截画面失败：{r.stderr.strip()[-200:]}")
            lst.append(p)
            lens.append(nf)
        if not jn:
            open(os.path.join(tmp, "list.txt"), "w", encoding="utf-8").write(
            "".join("file '" + p.replace("\\", "/").replace("'", "'\\''") + "'\n" for p in lst))  # Windows 路径统一正斜杠
            r = run(FF + ["-f", "concat", "-safe", "0", "-i", os.path.join(tmp, "list.txt"), "-c", "copy", out])
        else:
            fc, last = join_graph(lens, jn, fps)
            r = run(FF + sum((["-i", p] for p in lst), []) + ["-filter_complex", fc, "-map", last, "-r", f"{fps}"] + vopt + [out])
        if r.returncode:
            raise RuntimeError(f"拼画面失败：{r.stderr.strip()[-200:]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def draw_texts(items, w, h):
    """items: [{"text", "out", "size", "color", "stroke", "box"}]；空 text 画透明图。返回实际用到的字体名。"""
    spec = [dict(it, w=w, h=h, fonts=FONTS) for it in items]
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False)
        p = f.name
    try:
        out, err = osa(TEXT_JS, [p])
    finally:
        os.remove(p)
    if err:
        raise RuntimeError(f"画字幕图失败：{err}")
    return out


def caption_track(lines, dur, tmpdir, w, h, size):
    """lines: [{"text", "s", "e"}]（成片时间）。画成一串 PNG，写 ffconcat 清单（空档放透明图）。"""
    os.makedirs(tmpdir, exist_ok=True)
    blank = os.path.join(tmpdir, "blank.png")
    items = [{"text": "", "out": blank, "size": size, "color": [1, 1, 1], "stroke": 0, "box": 0}]
    for i, ln in enumerate(lines):
        items.append({"text": ln["text"], "out": os.path.join(tmpdir, f"c{i:04d}.png"), "size": size,
                      "color": [1, 1, 1], "stroke": -7.0, "box": 0})  # 负数＝描边＋填充：浅底也看得清
    font = draw_texts(items, w, h)
    seq, t = [], 0.0
    for i, ln in enumerate(lines):
        if ln["s"] > t + 0.01:
            seq.append((blank, ln["s"] - t))
        seq.append((items[i + 1]["out"], ln["e"] - ln["s"]))
        t = ln["e"]
    if dur > t:
        seq.append((blank, dur - t))
    body = ["ffconcat version 1.0"]
    for p, d in seq:
        body += [f"file '{p.replace(chr(92), '/')}'", f"duration {d:.3f}"]  # chr(92)＝反斜杠：Windows 路径统一正斜杠
    body.append(f"file '{seq[-1][0].replace(chr(92), '/')}'")
    path = os.path.join(tmpdir, "caps.ffconcat")
    open(path, "w", encoding="utf-8").write("\n".join(body) + "\n")
    return path, font
