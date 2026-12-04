#!/usr/bin/env python3
"""最小剪映草稿生成器（yiya-13-footage-edit 路线 B）。只用 Python 标准库，不装 pyJianYingDraft。

⚪ 草稿 JSON 的字段结构照 GuanYixuan/pyJianYingDraft（Apache-2.0，https://github.com/GuanYixuan/pyJianYingDraft）
读码整理：assets/draft_content_template.json、local_materials.py、segment.py、video_segment.py、audio_segment.py、
text_segment.py、track.py、script_file.py 的 export_json；草稿目录里另写 draft_info.json（同内容）借 linyqh/NarratoAI
（MIT）jianying_draft_builder.py 的做法（新版 Mac 剪映读这个文件名）。只照抄字段名和取值，不含其代码文本。

只生成新草稿，不读剪映存过的草稿：剪映 6+ 会把草稿加密，读回会失败（R4 §4）。每次修改都整份重建成 <名>-vN，
先写临时目录再改名（剪映扫描时看不到半份草稿，借 Hommy-master/capcut-mate download.js 的思路）。
**本机没装剪映，兼容性未测**，验法见 references/jianying-check.md。

轨道：口播（视频，带声音）／B-roll（视频，静音）／［原字幕带（视频，静音：成片同一时刻的下沿那一条，暗底＋原字幕，
摆在画面最下面）］／BGM（音频）／［字幕（文字）］。口播自带烧录字幕时有「原字幕带」、没有「字幕」轨。时间单位：微秒。

素材复制进草稿文件夹 materials/，路径写成剪映的「草稿目录占位符」＋相对路径（⚪ linyqh/NarratoAI（MIT）的写法；
剪映「素材复制到草稿」存出来的也是这个样子），草稿整个文件夹挪到哪都不丢媒体。剪映里认不认：未测。
"""
import json
import os
import shutil
import time
import uuid

US = 1_000_000
DRAFT_PH = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##"  # 剪映草稿目录占位符
MEDIA_DIR = "materials"
APP = {"app_id": 3704, "app_source": "lv", "app_version": "5.9.0", "os": "mac"}  # 模板值，os 改成 mac
MATERIAL_KEYS = [
    "ai_translates", "audio_balances", "audio_effects", "audio_fades", "audio_track_indexes", "audios", "beats",
    "canvases", "chromas", "color_curves", "digital_humans", "drafts", "effects", "flowers", "green_screens",
    "handwrites", "hsl", "images", "log_color_wheels", "loudnesses", "manual_deformations", "masks",
    "material_animations", "material_colors", "multi_language_refs", "placeholders", "plugin_effects",
    "primary_color_wheels", "realtime_denoises", "shapes", "smart_crops", "smart_relights", "sound_channel_mappings",
    "speeds", "stickers", "tail_leaders", "text_templates", "texts", "time_marks", "transitions", "video_effects",
    "video_trackings", "videos", "vocal_beautifys", "vocal_separations"]
CONFIG = {
    "adjust_max_index": 1, "attachment_info": [], "combination_max_index": 1, "export_range": None,
    "extract_audio_last_index": 1, "lyrics_recognition_id": "", "lyrics_sync": True, "lyrics_taskinfo": [],
    "maintrack_adsorb": True, "material_save_mode": 0, "multi_language_current": "none", "multi_language_list": [],
    "multi_language_main": "none", "multi_language_mode": "none", "original_sound_last_index": 1,
    "record_audio_last_index": 1, "sticker_max_index": 1, "subtitle_keywords_config": None,
    "subtitle_recognition_id": "", "subtitle_sync": True, "subtitle_taskinfo": [], "system_font_list": [],
    "video_mute": False, "zoom_info_params": None}


def us(sec):
    return int(round(float(sec) * US))


def _id():
    return uuid.uuid4().hex


def _tr(start, dur):
    """起点和终点各自取整再相减，避免相邻片段因舍入重叠 1 微秒。"""
    return {"start": us(start), "duration": us(start + dur) - us(start)}


class Draft:
    def __init__(self, name, width, height, fps):
        self.name, self.w, self.h, self.fps = name, int(width), int(height), float(fps)
        self.mat = {k: [] for k in MATERIAL_KEYS}
        self.tracks = []          # [{"type","name","segments"}]
        self._video_ids = {}      # 素材路径 -> material id（同一文件只登记一次）
        self._audio_ids = {}
        self.duration = 0

    # ---------- 素材 ----------
    def video_material(self, path, dur, w, h):
        path = os.path.abspath(path)
        if path not in self._video_ids:
            mid = _id()
            self._video_ids[path] = mid
            self.mat["videos"].append({
                "audio_fade": None, "category_id": "", "category_name": "local", "check_flag": 63487,
                "crop": {"upper_left_x": 0.0, "upper_left_y": 0.0, "upper_right_x": 1.0, "upper_right_y": 0.0,
                         "lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0, "lower_right_y": 1.0},
                "crop_ratio": "free", "crop_scale": 1.0, "duration": us(dur), "height": int(h), "id": mid,
                "local_material_id": "", "material_id": mid, "material_name": os.path.basename(path),
                "media_path": "", "path": path, "type": "video", "width": int(w)})
        return self._video_ids[path]

    def audio_material(self, path, dur):
        path = os.path.abspath(path)
        if path not in self._audio_ids:
            mid = _id()
            self._audio_ids[path] = mid
            self.mat["audios"].append({
                "app_id": 0, "category_id": "", "category_name": "local", "check_flag": 3,
                "copyright_limit_type": "none", "duration": us(dur), "effect_id": "", "formula_id": "", "id": mid,
                "local_material_id": mid, "music_id": mid, "name": os.path.basename(path), "path": path,
                "source_platform": 0, "type": "extract_music", "wave_points": []})
        return self._audio_ids[path]

    def _speed(self, register=True):
        sid = _id()
        if register:
            self.mat["speeds"].append({"curve_speed": None, "id": sid, "mode": 0, "speed": 1.0, "type": "speed"})
        return sid

    # ---------- 轨道与片段 ----------
    def track(self, ttype, name):
        t = {"type": ttype, "name": name, "segments": []}
        self.tracks.append(t)
        return t

    @staticmethod
    def _base(mid, at, dur, extra_refs):
        return {"enable_adjust": True, "enable_color_correct_adjust": False, "enable_color_curves": True,
                "enable_color_match_adjust": False, "enable_color_wheels": True, "enable_lut": True,
                "enable_smart_color_adjust": False, "last_nonzero_volume": 1.0, "reverse": False,
                "track_attribute": 0, "track_render_index": 0, "visible": True, "id": _id(), "material_id": mid,
                "target_timerange": _tr(at, dur), "common_keyframes": [], "keyframe_refs": [],
                "speed": 1.0, "extra_material_refs": extra_refs, "is_tone_modify": False}

    def add_video(self, track, path, at, dur, src_in, mdur, w, h, volume=1.0, scale=1.0, y=0.0):
        mid = self.video_material(path, mdur, w, h)
        seg = self._base(mid, at, dur, [self._speed()])
        seg.update({"source_timerange": _tr(src_in, dur), "volume": float(volume),
                    "clip": {"alpha": 1.0, "flip": {"horizontal": False, "vertical": False}, "rotation": 0.0,
                             "scale": {"x": float(scale), "y": float(scale)}, "transform": {"x": 0.0, "y": float(y)}},
                    "uniform_scale": {"on": True, "value": 1.0},
                    "hdr_settings": {"intensity": 1.0, "mode": 1, "nits": 1000}})
        track["segments"].append(seg)
        self.duration = max(self.duration, us(at + dur))
        return seg

    def add_audio(self, track, path, at, dur, src_in, mdur, volume=1.0):
        mid = self.audio_material(path, mdur)
        seg = self._base(mid, at, dur, [self._speed()])
        seg.update({"source_timerange": _tr(src_in, dur), "volume": float(volume), "clip": None, "hdr_settings": None})
        track["segments"].append(seg)
        self.duration = max(self.duration, us(at + dur))
        return seg

    def add_text(self, track, text, at, dur, size=8.0, y=-0.8):
        """字幕：白字黑描边，放在画面下方（transform_y=-0.8，pyJianYingDraft 注释里剪映导入字幕的取值）。"""
        mid = _id()
        content = {"styles": [{"fill": {"alpha": 1.0, "content": {"render_type": "solid",
                                                                    "solid": {"alpha": 1.0, "color": [1.0, 1.0, 1.0]}}},
                               "range": [0, len(text)], "size": size, "bold": False, "italic": False,
                               "underline": False,
                               "strokes": [{"content": {"solid": {"alpha": 1.0, "color": [0.0, 0.0, 0.0]}},
                                            "width": 40.0 / 100.0 * 0.2}]}],
                   "text": text}
        self.mat["texts"].append({"id": mid, "content": json.dumps(content, ensure_ascii=False), "typesetting": 0,
                                  "alignment": 1, "letter_spacing": 0.0, "line_spacing": 0.02, "line_feed": 1,
                                  "line_max_width": 0.82, "force_apply_line_max_width": False, "check_flag": 15,
                                  "type": "subtitle", "global_alpha": 1.0})
        seg = self._base(mid, at, dur, [self._speed(register=False)])  # 照库：文字片段的变速不登记进 speeds
        seg.update({"source_timerange": None, "volume": 1.0,
                    "clip": {"alpha": 1.0, "flip": {"horizontal": False, "vertical": False}, "rotation": 0.0,
                             "scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": float(y)}},
                    "uniform_scale": {"on": True, "value": 1.0}})
        track["segments"].append(seg)
        self.duration = max(self.duration, us(at + dur))
        return seg

    # ---------- 导出 ----------
    def content(self):
        now = int(time.time() * US)
        tracks = []
        for i, t in enumerate(self.tracks):
            segs = sorted(t["segments"], key=lambda s: s["target_timerange"]["start"])
            for s in segs:
                s["render_index"] = i
                s["track_render_index"] = 0
            tracks.append({"attribute": 0, "flag": 0, "id": _id(), "is_default_name": not t["name"],
                           "name": t["name"], "segments": segs, "type": t["type"]})
        return {"canvas_config": {"height": self.h, "ratio": "original", "width": self.w}, "color_space": 0,
                "config": dict(CONFIG), "cover": None, "create_time": now, "duration": self.duration,
                "extra_info": None, "fps": self.fps, "free_render_index_mode_on": False, "group_container": None,
                "id": str(uuid.uuid4()).upper(), "keyframe_graph_list": [],
                "keyframes": {k: [] for k in ("adjusts", "audios", "effects", "filters", "handwrites", "stickers",
                                              "texts", "videos")},
                "last_modified_platform": dict(APP), "platform": dict(APP), "materials": self.mat,
                "mutable_config": None, "name": self.name, "new_version": "110.0.0", "relationships": [],
                "render_index_track_mode_on": False, "retouch_cover": None, "source": "default",
                "static_cover_image_path": "", "time_marks": None, "tracks": tracks, "update_time": now,
                "version": 360000}

    def meta(self, folder):
        now = int(time.time() * US)
        return {"cloud_package_completed_time": "", "draft_cloud_capcut_purchase_info": "",
                "draft_cloud_last_action_download": False, "draft_cloud_materials": [],
                "draft_cloud_purchase_info": "", "draft_cloud_template_id": "", "draft_cloud_tutorial_info": "",
                "draft_cloud_videocut_purchase_info": "", "draft_cover": "", "draft_deeplink_url": "",
                "draft_enterprise_info": {"draft_enterprise_extra": "", "draft_enterprise_id": "",
                                          "draft_enterprise_name": "", "enterprise_material": []},
                "draft_fold_path": folder, "draft_id": str(uuid.uuid4()).upper(), "draft_is_ai_packaging_used": False,
                "draft_is_ai_shorts": False, "draft_is_ai_translate": False, "draft_is_article_video_draft": False,
                "draft_is_from_deeplink": "false", "draft_is_invisible": False,
                "draft_materials": [{"type": t, "value": []} for t in (0, 1, 2, 3, 6, 7, 8)],
                "draft_materials_copied_info": [], "draft_name": os.path.basename(folder), "draft_new_version": "",
                "draft_removable_storage_device": "", "draft_root_path": os.path.dirname(folder),
                "draft_segment_extra_info": [], "draft_type": "", "tm_draft_cloud_completed": "",
                "tm_draft_cloud_modified": 0, "tm_draft_create": now, "tm_draft_modified": now,
                "tm_draft_removed": 0, "tm_duration": self.duration}

    def save(self, parent, folder_name, copy_media=True):
        """整份写进 parent/.tmp-<名>，写完再改名成 parent/<名>。目标已存在就拒绝（版本只增，不覆盖）。
        copy_media：素材复制进草稿文件夹（默认）；False 时保留绝对路径（挪了工作目录剪映会显示媒体丢失）。"""
        parent = os.path.abspath(parent)
        final = os.path.join(parent, folder_name)
        if os.path.exists(final):
            raise FileExistsError(f"{final} 已存在：草稿只出新版本，不覆盖")
        tmp = os.path.join(parent, ".tmp-" + folder_name)
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(os.path.join(tmp, MEDIA_DIR))
        content = self.content()
        if copy_media:  # 用到的素材复制进草稿文件夹，路径改成占位符＋相对路径（同名的加序号）
            used = {}
            for m in content["materials"]["videos"] + content["materials"]["audios"]:
                src = m["path"]
                if src not in used:
                    base, ext = os.path.splitext(os.path.basename(src))
                    name, k = base + ext, 1
                    while name in used.values():
                        k += 1
                        name = f"{base}-{k}{ext}"
                    shutil.copy2(src, os.path.join(tmp, MEDIA_DIR, name))
                    used[src] = name
                m["path"] = f"{DRAFT_PH}/{MEDIA_DIR}/{used[src]}"
        body = json.dumps(content, ensure_ascii=False, indent=1)
        for fn in ("draft_content.json", "draft_info.json"):
            with open(os.path.join(tmp, fn), "w", encoding="utf-8") as f:
                f.write(body)
        with open(os.path.join(tmp, "draft_meta_info.json"), "w", encoding="utf-8") as f:
            json.dump(self.meta(final), f, ensure_ascii=False, indent=1)
        os.rename(tmp, final)
        return final


def validate(folder, expect_tracks=("video", "video", "audio", "text")):
    """G7 能机检的部分：文件齐、JSON 能读、轨道分开且种类对、每段引用的素材存在、素材文件在、同轨不重叠、
    截取范围不超素材长度。剪映能不能真打开——本机没装剪映，测不了，返回里写明。"""
    probs = []
    try:
        c = json.load(open(os.path.join(folder, "draft_content.json"), encoding="utf-8"))
        json.load(open(os.path.join(folder, "draft_meta_info.json"), encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"ok": False, "problems": [f"草稿文件读不出来：{e}"], "tracks": []}
    mats = {m["id"]: m for k in ("videos", "audios", "texts") for m in c["materials"].get(k, [])}
    speeds = {m["id"] for m in c["materials"].get("speeds", [])}
    outside = 0
    for m in c["materials"].get("videos", []) + c["materials"].get("audios", []):
        p = m["path"].replace(DRAFT_PH, os.path.abspath(folder), 1)
        outside += not m["path"].startswith(DRAFT_PH)
        if not os.path.isfile(p):
            probs.append(f"素材文件不在：{os.path.basename(p)}（剪映里会显示媒体丢失）")
    types = [t["type"] for t in c["tracks"]]
    for want in set(expect_tracks):
        if types.count(want) < list(expect_tracks).count(want):
            probs.append(f"{want} 轨少了：实际 {types}")
    for t in c["tracks"]:
        prev = -1
        for s in sorted(t["segments"], key=lambda s: s["target_timerange"]["start"]):
            tr = s["target_timerange"]
            if tr["start"] < prev:
                probs.append(f"「{t['name']}」轨有片段重叠（{tr['start'] / US:.2f} 秒）")
            prev = tr["start"] + tr["duration"]
            m = mats.get(s["material_id"])
            if m is None:
                probs.append(f"「{t['name']}」轨有片段引用的素材不存在")
                continue
            src = s.get("source_timerange")
            if src and "duration" in m and src["start"] + src["duration"] > m["duration"] + 1000:
                probs.append(f"「{t['name']}」轨 {tr['start'] / US:.2f} 秒处截取超出素材长度")
            if t["type"] != "text" and not set(s["extra_material_refs"]) <= speeds:
                probs.append(f"「{t['name']}」轨有片段的变速引用不存在")
    return {"ok": not probs, "problems": probs, "tracks": [f"{t['type']}:{t['name']}({len(t['segments'])})"
                                                          for t in c["tracks"]],
            "duration": c["duration"] / US, "media_outside_draft": outside, "jianying_opened": "未测（本机没装剪映）"}
