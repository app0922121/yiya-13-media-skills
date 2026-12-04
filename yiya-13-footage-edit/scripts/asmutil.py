#!/usr/bin/env python3
"""路线 B（assemble.py / asmverify.py）共用的小工具：报错、跑命令、文件指纹、读媒体信息、抽帧小图、读写 JSON。
1.2.1 从 assemble.py 拆出（assemble.py 到了 799 行），函数本身没改。"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCENE_THR = 0.3         # ffmpeg 场景切换阈值（R4 G1）
TARGET_I, TARGET_TP = -14.0, -1.0   # G4：⚪ video-use 成片 -14 LUFS、真峰值 ≤ -1 dBTP
BAND_DARK = 0.35        # B-roll 段字幕带压暗到原亮度的 35%（半透明暗底）


def die(problem, effect, fix):
    print(f"出了什么问题：{problem}\n会怎样：{effect}\n下一步：{fix}", file=sys.stderr)
    sys.exit(2)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def need(tool):
    if shutil.which(tool) is None:
        die(f"本机找不到 {tool}", "没法切素材和出片", "电脑路线需要 ffmpeg 和 auto-editor；装不了就走「没有脚本时」的剪映做法")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def probe(path):
    r = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path])
    if r.returncode:
        die(f"读不出 {os.path.basename(path)} 的信息", "这个文件用不了", "换一个能正常播放的文件")
    info = json.loads(r.stdout)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    out = {"dur": float(info["format"].get("duration") or 0), "has_audio": a is not None, "video": v is not None,
           "channels": int(a.get("channels") or 2) if a else 0}
    if v:
        w, h = int(v["width"]), int(v["height"])
        rot = 0
        for sd in v.get("side_data_list", []) or []:
            rot = int(float(sd.get("rotation", 0) or 0))
        rot = rot or int(v.get("tags", {}).get("rotate", 0) or 0)
        if abs(rot) % 180 == 90:
            w, h = h, w
        num, den = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "30/1").split("/")
        fps = float(num) / float(den or 1) if float(den or 1) else 30.0
        out.update({"w": w, "h": h, "codec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt"),
                    "fps": round(fps, 3) if fps > 0 else 30.0, "rotation": rot})
    return out


def scene_cuts(path, thr=SCENE_THR):
    r = run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-an", "-vf", f"select='gt(scene,{thr})',showinfo",
             "-f", "null", "-"])
    return [round(float(m), 3) for m in re.findall(r"pts_time:([0-9.]+)", r.stderr)]


def gray_at(path, t, crop=None, size=(32, 18)):
    """t 秒那一帧（可先裁一块、或先过一段滤镜）缩成灰度小图，给「画面到底变没变」「字幕带是不是原样」做实测。"""
    vf = (crop + "," if crop else "") + f"scale={size[0]}:{size[1]}:flags=area,format=gray"
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(t, 0):.3f}", "-i", path, "-frames:v", "1",
                        "-vf", vf, "-f", "rawvideo", "-"], capture_output=True)
    return r.stdout


def frame_at(video, t, out, w=320):
    run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", video, "-frames:v", "1",
         "-vf", f"scale={w}:-2", out])
    return os.path.exists(out)


def load_json(p, what):
    if not os.path.exists(p):
        die(f"找不到 {os.path.basename(p)}", f"没有{what}就没法往下走", "先跑 prep，再按 todo 文件补全另存")
    return json.load(open(p, encoding="utf-8"))


def dump(obj, p):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def import_shared(name):
    """共用代码副本（tools/sync_shared.py 复制进本 scripts/）。开发期副本还没同步时退到正本所在 skill 找。"""
    try:
        return __import__(name)
    except ImportError:
        owner = {"mixlib": "yiya-13-audio-cut", "sources": "yiya-13-footage-grab"}[name]
        p = os.path.join(os.path.dirname(os.path.dirname(HERE)), owner, "scripts")
        if os.path.isfile(os.path.join(p, name + ".py")):
            sys.path.append(p)
            return __import__(name)
        die(f"缺 {name}.py", "声音混音或来源检查做不了", "重新安装本 skill（包里应带这个文件）")


def next_version(work):
    ns = [int(m.group(1)) for p in os.listdir(work) for m in [re.match(r"final_v(\d+)\.mp4$", p)] if m]
    return max(ns, default=0) + 1
