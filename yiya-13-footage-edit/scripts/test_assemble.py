#!/usr/bin/env python3
"""路线 B（assemble.py / planck.py / jydraft.py）测试。运行：python3 -I test_assemble.py
纯逻辑部分不需要 ffmpeg；最后一组端到端用合成小片真跑 prep → check → render → verify（缺 ffmpeg/auto-editor 自动跳过）。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jydraft  # noqa: E402
import planck  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def words(*items):
    """items: (文字, 起, 止, 末尾标点)；字在区间里均分"""
    out = []
    for text, s, e, p in items:
        step = (e - s) / len(text)
        for i, ch in enumerate(text):
            out.append({"t": ch, "s": round(s + i * step, 3), "e": round(s + (i + 1) * step, 3)})
        if p:
            out[-1]["p"] = p
    return out


def aroll_of(ws, dur):
    return {"words": ws, "sentences": planck.sentences(ws), "dur": dur, "cuts": []}


class LogicTest(unittest.TestCase):
    def setUp(self):
        self.ws = words(("为什么对着镜头就说不好", 0.0, 4.0, "？"), ("就像左手画圆右手画方", 4.5, 9.0, "。"),
                        ("今天教你三个办法", 9.5, 14.0, "。"), ("记得收藏", 14.5, 16.0, "。"))
        self.ar = aroll_of(self.ws, 16.0)
        self.index = {"clips": [{"id": "F01", "dur": 10.0, "segments": [
            {"in": 0.0, "out": 6.0, "usable": True, "desc": "手在纸上画圆"},
            {"in": 6.0, "out": 10.0, "usable": False, "desc": "糊了"}]},
            {"id": "F02", "dur": 5.0, "segments": [{"in": 0.0, "out": 5.0, "usable": True, "desc": ""}]}]}
        self.plan = {"hook": ["s01"], "cta": ["s04"], "broll": [], "zoom": []}

    def b(self, **kw):
        e = {"line": "s02", "cue": "左手画圆", "clip": "F01", "in": 0.5, "dur": 3.0, "relevance": "证明",
             "reason": "F01 手在纸上画圆"}
        e.update(kw)
        return e

    def test_sentences_split_on_punct(self):
        self.assertEqual([s["id"] for s in self.ar["sentences"]], ["s01", "s02", "s03", "s04"])

    def test_map_words_follows_reordered_ranges(self):
        # 钩子（原片 10–12 秒）被 auto-cut 挪到最前：成片 0–2 秒是它，之后才是原片 0–4 秒
        ws = words(("开头", 0.0, 4.0, ""), ("钩子", 10.0, 12.0, ""))
        m = planck.map_words(ws, [[10.0, 12.0], [0.0, 4.0]])
        self.assertEqual([w["t"] for w in m], ["钩", "子", "开", "头"])
        self.assertAlmostEqual(m[2]["s"], 2.0, places=2)
        self.assertEqual(len(planck.map_words(ws, [[0.0, 4.0]])), 2)  # 被剪掉的字不出现

    def test_map_words_speed(self):
        m = planck.map_words(words(("一二", 2.0, 4.0, "")), [[0.0, 4.0]], speed=2.0)
        self.assertAlmostEqual(m[0]["s"], 1.0, places=3)

    def test_cue_time(self):
        st = self.ar["sentences"][1]
        self.assertAlmostEqual(planck.cue_time(self.ws, st, "右手"), 4.5 + 6 * 0.45, places=2)
        self.assertIsNone(planck.cue_time(self.ws, st, "打游戏"))

    def test_good_plan_passes(self):
        self.plan["broll"] = [self.b()]
        items, blocks, warns = planck.resolve(self.plan, self.ar, self.index)
        self.assertEqual(blocks, [])
        self.assertAlmostEqual(items[0]["at"], 4.5 + 2 * 0.45, places=2)

    def test_irrelevant_blocks(self):  # G2：自评无关＝阻断；没写理由＝阻断
        self.plan["broll"] = [self.b(relevance="无关"), self.b(line="s03", cue="三个办法", clip="F01", **{"in": 3.0},
                                                               reason="")]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("无关" in x for x in blocks))
        self.assertTrue(any("没写理由" in x for x in blocks))

    def test_hook_and_cta_not_covered(self):  # G3
        self.plan["broll"] = [self.b(line="s01", cue="镜头", dur=2.0)]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("钩子" in x for x in blocks))
        self.plan["broll"] = [self.b(line="s04", cue="收藏", dur=1.5)]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("结尾" in x for x in blocks))

    def test_duration_limits(self):  # G6
        for d in (1.0, 9.0):
            self.plan["broll"] = [self.b(dur=d)]
            _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
            self.assertTrue(any("1.5–8.0" in x for x in blocks), d)

    def test_unusable_or_undescribed_segment_blocks(self):
        self.plan["broll"] = [self.b(**{"in": 6.5})]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("可用" in x for x in blocks))
        self.plan["broll"] = [self.b(clip="F02", **{"in": 0.0})]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("画面描述" in x for x in blocks))

    def test_overlap_and_adjacent_same_shot(self):
        self.plan["broll"] = [self.b(dur=2.0), self.b(line="s03", cue="今天", **{"in": 1.0}, dur=2.0)]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("同一段画面" in x for x in blocks))
        self.plan["broll"] = [self.b(dur=6.0), self.b(line="s02", cue="右手", **{"in": 3.0})]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("重叠" in x for x in blocks))

    def test_bad_cue_and_crop(self):
        self.plan["broll"] = [self.b(cue="打游戏"), self.b(line="s03", cue="今天", crop_bottom=0.6)]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("不在这句里" in x for x in blocks))
        self.assertTrue(any("crop_bottom" in x for x in blocks))

    def test_static_gaps_and_suggestion(self):  # G1
        self.assertEqual(planck.static_gaps([4.0, 12.0], 16.0), [])
        self.assertEqual(planck.static_gaps([2.0], 16.0), [[2.0, 16.0]])
        self.assertEqual(planck.static_gaps([], 8.0), [])          # 正好 8 秒不算超
        g = planck.suggest([0.0, 9.0], self.ar["sentences"], self.plan, ["F02"])
        self.assertEqual(g["suggest"], "换景别")                     # 落在钩子句：要露脸
        g = planck.suggest([9.2, 14.2], self.ar["sentences"], self.plan, ["F02"])
        self.assertEqual(g["suggest"], "切素材")
        g = planck.suggest([9.2, 14.2], self.ar["sentences"], self.plan, [])
        self.assertEqual(g["suggest"], "换景别")
        self.assertEqual(set(g["also"]) | {g["suggest"]}, set(planck.CHANGES))

    def test_sub_chunks_no_overlap_and_not_every_char(self):
        # 回归：无标点的字曾被当成逗号，每 4 个字断一行
        ch = planck.sub_chunks(self.ws, self.ar["sentences"])
        self.assertTrue(all(len(c["text"]) >= 4 for c in ch[:-1]))
        self.assertLessEqual(max(len(c["text"]) for c in ch), planck.SUB_MAX_CHARS)
        self.assertTrue(all(a["e"] <= b["s"] + 1e-6 for a, b in zip(ch, ch[1:])))

    def test_zoom_must_be_visible(self):  # 评测 12-04：1.08 倍成片里看不出来
        self.plan["zoom"] = [{"line": "s03", "cue": "今天", "dur": 2.0, "scale": 1.08, "reason": "x"}]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("1.15" in x for x in blocks))
        self.plan["zoom"][0]["scale"] = 1.15
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertEqual(blocks, [])

    def test_seen_events_need_real_change(self):  # 8 秒检查：计划里的换画面要实测真变了才算
        items = [{"at": 2.0, "dur": 3.0}]
        ok, rows = planck.seen_events(items, {2.0: 30.0, 5.0: 2.0})
        self.assertEqual(ok, [2.0])
        self.assertEqual([r["seen"] for r in rows], [True, False])
        self.assertEqual(planck.static_gaps([2.0] + ok, 16.0), [[2.0, 16.0]])

    def test_edl(self):
        txt = planck.edl("t", [{"src": "/a/b.mp4", "in": 1.0, "at": 2.0, "dur": 1.5}], 25)
        self.assertIn("00:00:01:00 00:00:02:13 00:00:02:00 00:00:03:13", txt)


class CoverRuleTest(unittest.TestCase):
    """盲评 12-04 P0：素材里有人在说话不能当 B-roll；只盖口播里「人正对镜头说话」的镜头。"""
    def setUp(self):
        self.ws = words(("为什么对着镜头就说不好", 0.0, 4.0, "？"), ("就像左手画圆右手画方", 4.5, 9.0, "。"),
                        ("今天教你三个办法", 9.5, 14.0, "。"), ("记得收藏", 14.5, 16.0, "。"))
        self.ar = aroll_of(self.ws, 16.0)
        lab = ["说话"] * 9 + ["有大字"] * 3 + ["没大脸"] * 4    # 0–8 秒说话，9–11 秒举字卡，12–15 秒空镜
        self.ar["tags"] = [{"t": t + 0.5, "label": x, "face_h": 0.3 if x != "没大脸" else 0.0} for t, x in enumerate(lab)]
        self.index = {"clips": [{"id": "F01", "dur": 10.0, "segments": [
            {"in": 0.0, "out": 5.0, "usable": True, "desc": "手在纸上画圆", "talking": False},
            {"in": 5.0, "out": 10.0, "usable": True, "desc": "别的主播对镜头讲话", "talking": True,
             "talking_auto": True}]}]}
        self.plan = {"hook": ["s01"], "cta": [], "broll": [], "zoom": []}

    def b(self, **kw):
        e = {"line": "s02", "cue": "左手画圆", "clip": "F01", "in": 0.5, "dur": 3.0, "relevance": "说明", "reason": "画圆"}
        e.update(kw)
        return e

    def test_talking_footage_blocked(self):
        self.plan["broll"] = [self.b(**{"in": 5.5})]
        items, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("有人在说话" in x and "穿帮" in x for x in blocks), blocks)
        self.index["clips"][0]["segments"][1]["talking_ok"] = "看过：其实在笑，没说话"
        _, blocks, warns = planck.resolve(self.plan, self.ar, self.index)
        self.assertEqual(blocks, [])
        self.assertTrue(any("放行" in x for x in warns))

    def test_quiet_footage_on_talking_shot_passes(self):
        self.plan["broll"] = [self.b()]
        self.assertEqual(planck.resolve(self.plan, self.ar, self.index)[1], [])

    def test_broll_over_card_or_empty_shot_blocked(self):
        self.plan["broll"] = [self.b(line="s03", cue="今天", dur=2.0)]   # 9.5–11.5 秒：字卡
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("有大字" in x for x in blocks), blocks)
        self.plan["broll"][0]["cover_ok"] = "字卡是背景海报，误判"
        _, blocks, warns = planck.resolve(self.plan, self.ar, self.index)
        self.assertEqual(blocks, [])
        self.assertTrue(any("放行" in x for x in warns))

    def test_zoom_needs_face_and_warns_on_text(self):
        self.plan["zoom"] = [{"line": "s03", "cue": "今天", "dur": 2.0, "scale": 1.3, "reason": "x"}]
        _, blocks, warns = planck.resolve(self.plan, self.ar, self.index)  # 字卡上有本人大脸：能放大，但提醒裁字
        self.assertEqual(blocks, [])
        self.assertTrue(any("裁掉" in x for x in warns))
        self.plan["zoom"] = [{"line": "s04", "cue": "收藏", "dur": 1.5, "scale": 1.3, "reason": "x"}]
        _, blocks, _ = planck.resolve(self.plan, self.ar, self.index)
        self.assertTrue(any("没大脸" in x for x in blocks), blocks)

    def test_unknown_tags_only_warn(self):
        self.ar["tags"] = [{"t": t + 0.5, "label": "未知"} for t in range(16)]
        self.plan["broll"] = [self.b(line="s03", cue="今天", dur=2.0)]
        _, blocks, warns = planck.resolve(self.plan, self.ar, self.index)
        self.assertEqual(blocks, [])
        self.assertTrue(any("没能自动判断" in x for x in warns))

    def test_frame_tag_and_label(self):
        face = [[0.4, 0.2, 0.2, 0.3]]
        self.assertEqual(planck.label_of(planck.frame_tag(face, [])), "说话")
        card = [[0.2, 0.3, 0.4, 0.1]]                                        # 画面中间一大行字
        self.assertEqual(planck.label_of(planck.frame_tag(face, card)), "有大字")
        subs = [[0.2, 0.88, 0.6, 0.08]]                                       # 字幕带里的字不算
        self.assertEqual(planck.label_of(planck.frame_tag(face, subs, 0.84)), "说话")
        self.assertEqual(planck.label_of(planck.frame_tag([[0.6, 0.3, 0.05, 0.09]], [])), "没大脸")  # 走向镜头的远景
        self.assertEqual(planck.label_of(planck.frame_tag([], []), static=True), "静态图卡")
        self.assertEqual(planck.label_of(planck.frame_tag(None, [])), "未知")

    def test_talking_of(self):
        self.assertTrue(planck.talking_of([0.6, 0.6, 0.6], 0.7))
        self.assertFalse(planck.talking_of([0.6, 0.6, 0.6], 0.2))           # 脸清楚但嘴不动
        self.assertFalse(planck.talking_of([0.0, 0.05, 0.0], None))         # 没脸
        self.assertIsNone(planck.talking_of([0.6, None], 0.7))              # 检测没跑起来：判断不了

    def test_stretches_and_suggest(self):
        st = planck.stretches(self.ar["tags"])
        self.assertEqual([x["label"] for x in st], ["说话", "有大字", "没大脸"])
        self.assertEqual((st[1]["from"], st[1]["to"]), (9.0, 12.0))
        g = planck.suggest([12.0, 16.0], self.ar["sentences"], self.plan, ["F02"], self.ar["tags"])
        self.assertEqual(g["suggest"], "弹花字")                              # 空镜段不能切素材，也没脸可放大
        g = planck.suggest([9.0, 12.0], self.ar["sentences"], self.plan, ["F02"], self.ar["tags"])
        self.assertEqual(g["suggest"], "换景别")

    def test_band_text_check(self):
        w, h = 40, 10
        orig = bytes([250 if 15 <= i % w < 25 and 3 <= i // w <= 6 else 120 for i in range(w * h)])
        good = bytes([250 if 15 <= i % w < 25 and 3 <= i // w <= 6 else 30 for i in range(w * h)])
        r = planck.band_text_check(orig, good, w, h)
        self.assertTrue(r["text_px"] > 0 and r["text_diff"] == 0 and r["bg_p95"] <= 40, r)
        r = planck.band_text_check(orig, orig, w, h)                          # 原片背景露出来
        self.assertGreater(r["bg_p95"], 110)

    def test_student_report_plain(self):
        items, _, _ = planck.resolve({"hook": ["s01"], "cta": [], "broll": [self.b()], "zoom": []}, self.ar, self.index)
        g = {"G1": {"gaps": [{"from": 9.0, "to": 18.0, "text": "今天教你", "suggest": "换景别"}], "too_subtle": []},
             "G4": {"under_measured_db": None}, "G9": {"pass": True}}
        txt = planck.student_report(2, 16.0, items, g, ["F01.mp4 来源黄档：发布前请学员看一眼（G5）"], 606, None, "k-v2")
        self.assertNotIn("{", txt)
        self.assertNotIn("/Users", txt)
        self.assertNotIn("G5", txt)
        for must in ("final_v2.mp4", "手在纸上画圆", "8 秒检查", "剪映专业版", "手机剪映打不开", "请你看一眼"):
            self.assertIn(must, txt)

    def test_sub_key_filter(self):
        f = planck.sub_key(1280, 114, (10, 60))
        self.assertIn("alphamerge", f)
        self.assertIn("between(Y,10,60)", f)
        self.assertIsNone(planck.band_rows({"subs": {"found": False}, "h": 720}, 606))
        lo, hi = planck.band_rows({"subs": {"found": True, "rows": [155, 165]}, "h": 720}, 606)
        self.assertTrue(lo < 620 - 606 and hi > 664 - 606, (lo, hi))

def fake_frames(n, w, h, band=None, stripes=False):
    """合成灰度小图：band=(y0, y1) 处在画面中段画密集黑白笔画（像字幕，每帧不同）；stripes=全幅竖条纹（像窗帘）。"""
    out = []
    for k in range(n):
        px = bytearray([90] * (w * h))
        for y in range(h):
            for x in range(w):
                if stripes and (x // 3) % 2:
                    px[y * w + x] = 200
                if band and band[0] <= y <= band[1] and int(w * 0.25) <= x < int(w * 0.75) and (x * 7 + k + y // 3) % 4 < 2:
                    px[y * w + x] = 250 if (x + k) % 2 else 10
        out.append(bytes(px))
    return out


class SubsBandTest(unittest.TestCase):
    """口播底部烧录字幕：检测、字幕带上沿、计划覆盖、换景别裁框、剪映取景。"""
    def test_detects_bottom_band(self):
        r = planck.subs_band(fake_frames(8, 160, 90, band=(76, 82)), 160, 90)
        self.assertTrue(r["found"])
        self.assertEqual(r["rows"], [76, 82])
        y0 = planck.band_top(r["rows"], 90, 720)
        self.assertTrue(590 <= y0 < 608 and y0 % 2 == 0, y0)

    def test_no_band_on_plain_or_texture(self):
        self.assertFalse(planck.subs_band(fake_frames(6, 160, 90), 160, 90)["found"])
        self.assertFalse(planck.subs_band(fake_frames(6, 160, 90, stripes=True), 160, 90)["found"])  # 窗帘纹理
        self.assertFalse(planck.subs_band(fake_frames(6, 160, 90, band=(20, 26)), 160, 90)["found"])  # 上半部的字不算

    def test_band_of_plan_overrides_detection(self):
        ar = {"subs": {"found": True, "y0": 606}}
        self.assertEqual(planck.band_of({}, ar), 606)
        self.assertIsNone(planck.band_of({"subs_band": None}, ar))      # 模型看过：其实没有
        self.assertEqual(planck.band_of({"subs_band": {"y0": 590}}, ar), 590)
        self.assertIsNone(planck.band_of({}, {"subs": {"found": False}}))

    def test_zoom_crop_stays_above_band(self):
        W, H, band = 1280, 720, 606
        for sc in (1.15, 1.25, 1.5, 2.0):
            x, y, cw, ch = planck.zoom_crop(W, H, sc, band)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(y + ch, H)
            visible_src_bottom = y + band / sc  # 放大后画面上方 band 行对应原片的最下一行
            self.assertLessEqual(visible_src_bottom, band + 1, sc)  # 看得见的部分不含原字幕
        x, y, cw, ch = planck.zoom_crop(W, H, 1.25)
        self.assertEqual((x, y), (128, 72))                           # 没有字幕带：中心放大
        self.assertAlmostEqual(planck.jy_zoom_y(H, y, 1.25), 0.0, places=3)

    def test_jy_zoom_y_maps_crop_top_to_frame_top(self):
        H, sc, cy = 720, 1.25, 14
        ty = planck.jy_zoom_y(H, cy, sc)
        self.assertAlmostEqual((cy - H / 2) * sc + H / 2 - ty * H / 2, 0.0, places=1)

    def test_jy_place_matches_render(self):
        self.assertEqual(planck.jy_place(1280, 720, 720, 1280, 720, 0.2, True), (1.25, -0.25))  # 老行为不变
        self.assertEqual(planck.jy_place(1280, 720, 720, 720, 1280, 0.0, False), (1.0, 0.0))  # 竖屏放进横屏
        s, y = planck.jy_place(1280, 720, 606, 1280, 720, 0.18, True)
        self.assertAlmostEqual(s, 606 / (720 * 0.82), places=3)       # 有用部分刚好铺满上方 606 行
        top = 360 - y * 360 - 720 * s / 2                              # 素材上沿（像素）
        self.assertAlmostEqual(top + 720 * s * 0.82 / 2, 303, delta=1)  # 有用部分中心在上方区域中线


class DraftTest(unittest.TestCase):
    def test_build_validate_and_no_overwrite(self):
        d = tempfile.mkdtemp()
        media = os.path.join(d, "a.mp4")
        open(media, "wb").write(b"x")
        dr = jydraft.Draft("t", 1280, 720, 25)
        tv, tb, ta, tt = dr.track("video", "口播"), dr.track("video", "B-roll"), dr.track("audio", "BGM"), dr.track("text", "字幕")
        dr.add_video(tv, media, 0, 10, 0, 10, 1280, 720)
        dr.add_video(tb, media, 2, 3, 1, 10, 720, 1280, volume=0.0, scale=1.25, y=-0.25)
        dr.add_audio(ta, media, 0, 10, 0, 10)
        dr.add_text(tt, "第一行", 0.1, 0.36)      # 回归：舍入后不能和下一条重叠 1 微秒
        dr.add_text(tt, "第二行", 0.46, 1.0)
        out = dr.save(d, "t-v1")
        rep = jydraft.validate(out)
        self.assertTrue(rep["ok"], rep)
        self.assertFalse(os.path.exists(os.path.join(d, ".tmp-t-v1")))
        self.assertTrue(os.path.isfile(os.path.join(out, "draft_info.json")))
        with self.assertRaises(FileExistsError):
            dr.save(d, "t-v1")
        os.remove(media)
        self.assertTrue(jydraft.validate(out)["ok"])   # 素材已复制进草稿：原文件挪走也不丢
        os.remove(os.path.join(out, jydraft.MEDIA_DIR, "a.mp4"))
        self.assertFalse(jydraft.validate(out)["ok"])  # 草稿里的副本丢了要报
        shutil.rmtree(d)

    def test_media_copied_relative_and_moved_folder_still_ok(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "x"))
        os.makedirs(os.path.join(d, "y"))
        m1, m2 = os.path.join(d, "x", "a.mp4"), os.path.join(d, "y", "a.mp4")   # 同名不同文件
        open(m1, "wb").write(b"1")
        open(m2, "wb").write(b"2")
        dr = jydraft.Draft("t", 1280, 720, 25)
        tv, tband = dr.track("video", "口播"), dr.track("video", "原字幕带")
        dr.add_video(tv, m1, 0, 10, 0, 10, 1280, 720)
        seg = dr.add_video(tband, m2, 2, 3, 0, 3, 1280, 114, volume=0.0, y=-round(606 / 720, 4))
        out = dr.save(d, "t-v1")
        c = json.load(open(os.path.join(out, "draft_content.json")))
        paths = [m["path"] for m in c["materials"]["videos"]]
        self.assertTrue(all(p.startswith(jydraft.DRAFT_PH + "/materials/") for p in paths), paths)
        self.assertEqual(len(set(paths)), 2)
        self.assertNotIn(d, json.dumps(c["materials"]))                 # 素材不再写绝对路径
        self.assertAlmostEqual(seg["clip"]["transform"]["y"], -0.8417, places=3)  # 字幕带那一条贴到画面最下沿
        moved = os.path.join(d, "moved")
        shutil.move(out, moved)
        rep = jydraft.validate(moved, ("video", "video"))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["media_outside_draft"], 0)
        shutil.rmtree(d)


HAVE = all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "auto-editor")) and all(
    os.path.isfile(os.path.join(HERE, f)) for f in ("mixlib.py", "sources.py"))


@unittest.skipUnless(HAVE, "需要 ffmpeg、auto-editor 和 mixlib.py/sources.py 副本")
class F12Test(unittest.TestCase):
    """1.2.1（第三轮盲评）：推近残影、换景别吸附句界、没素材时的花字建议。"""
    def setUp(self):
        # 仿 koubo 60–70 秒：一句长话中间没有停顿，句末停 0.3 秒再接下一句
        self.ws = words(("你看啊刚才这一整段话如果让我对着镜头一口气连贯的说下来还不出错", 60.0, 66.2, ""),
                        ("这其实是有难度的但是呢", 66.5, 69.9, "。"), ("但如果把很长的一段话", 72.4, 76.8, "。"))
        self.ar = {**aroll_of(self.ws, 80.0), "h": 720, "subs": {"found": True, "y0": 606, "rows": [155, 165]}}
        self.plan = {"hook": [], "cta": [], "broll": [], "subs_band": {"y0": 606},
                     "zoom": [{"line": "s01", "cue": "如果让我", "dur": 3.5, "scale": 1.25, "reason": "x"}]}

    def test_phrase_cuts_on_pauses(self):
        starts, ends = planck.phrase_cuts(self.ws)
        self.assertIn(60.0, starts)
        self.assertIn(66.4, starts)               # 停顿 0.3 秒：进在下一句前 0.1 秒
        self.assertIn(66.3, ends)                 # 出在上一句后 0.1 秒
        self.assertIn(70.0, ends)                 # 停顿 2.5 秒：出在句尾后 0.1 秒，不拖过整段停顿
        self.assertEqual(len([c for c in starts + ends if 60.0 < c < 66.2]), 0)   # 句子中间没有剪点

    def test_zoom_snaps_to_sentence_bounds(self):
        items, blocks, warns = planck.resolve(self.plan, self.ar, {"clips": []})
        self.assertEqual(blocks, [])
        z = items[0]
        self.assertEqual((z["at"], round(z["at"] + z["dur"], 3)), (60.0, 66.3))   # 计划 62.2–65.7 → 整句
        self.assertTrue(planck.BROLL_MIN <= z["dur"] <= planck.BROLL_MAX)
        self.assertIn("planned", z)
        self.plan["zoom"][0]["snap"] = False
        items, _, _ = planck.resolve(self.plan, self.ar, {"clips": []})
        self.assertNotIn("planned", items[0])

    def test_snap_respects_limits(self):
        cuts = planck.phrase_cuts(self.ws)
        self.assertIsNone(planck.snap_span(62.2, 3.5, cuts, aroll_cuts=[63.0]))   # 整句都跨镜头切换：不挪
        self.assertEqual(planck.snap_span(62.2, 3.5, cuts, busy=[(59.0, 61.0)]),   # 起点碰到别的画面层：只挪终点
                         (62.2, 4.1, "起点"))
        self.assertEqual(planck.snap_span(66.6, 2.0, cuts), (66.4, 3.6, ""))        # 后一句整句（66.4–70.0）
        self.assertEqual(planck.snap_span(62.2, 3.5, cuts, busy=[(66.3, 70.0)], total=80.0, aroll_cuts=[50.0]),
                         (60.0, 6.3, ""))
        self.assertEqual(planck.snap_span(62.0, 5.0, cuts, total=80.0), (60.0, 6.3, ""))
        # 74.5 秒口播切镜头：终点挪到 66.3 会让 66.3–74.5 共 8.2 秒没变化（原计划 7.5 秒）→ 不收这一对
        self.assertEqual(planck.snap_span(62.0, 5.0, cuts, aroll_cuts=[74.5], total=80.0), (60.0, 7.0, "终点"))
        ws = words(("一二三四五六七八九十一二三四五六七八九十", 0.0, 20.0, "。"))
        items, _, warns = planck.resolve({"hook": [], "cta": [], "broll": [], "zoom": [
            {"line": "s01", "at": 5.0, "dur": 3.0, "scale": 1.25, "reason": "x"}]}, aroll_of(ws, 20.0), {"clips": []})
        self.assertEqual(items[0]["at"], 5.0)                                         # 20 秒没停顿：不挪、提醒
        self.assertTrue(any("句界" in w for w in warns))

    def test_zoom_fixed_point_at_band(self):
        W, H, band = 1280, 720, 606
        for sc in (1.15, 1.25, 1.4, 2.0):
            x, y, cw, ch = planck.zoom_crop(W, H, sc, band)
            self.assertAlmostEqual((band - y) * sc, band, delta=3)      # 字幕带上沿放大后还在原处：上面的东西不被推下去
            self.assertTrue(0 <= y and y + ch <= H)
        x, y, cw, ch = planck.zoom_crop(W, H, 1.25, band, keep=0.05)  # 会切到脸：让脸
        self.assertLessEqual(y, 36)
        tags = [{"t": 1.0, "keep": 0.3}, {"t": 2.0, "keep": 0.2}, {"t": 9.0, "keep": 0.1}]
        self.assertEqual(planck.span_tags(tags, 0.5, 2.0, "keep", min), 0.2)
        tag = planck.frame_tag([[0.4, 0.2, 0.2, 0.3]], [[0.1, 0.5, 0.3, 0.05], [0.3, 0.86, 0.3, 0.05]], 0.84)
        self.assertAlmostEqual(tag["keep"], 0.2 - planck.KEEP_ABOVE * 0.3)
        self.assertAlmostEqual(tag["text_bottom"], 0.55)                 # 字幕带里的字不算

    def test_zoom_frame_face_vs_card(self):
        W, H, band, rows = 1280, 720, 606, (3, 69)
        # koubo 63–66 秒：脸框上沿 0.12、纸最下一行 0.822——1.25 倍时脸和字保不全
        tags = [{"t": 64.0, "keep": 0.12, "text_bottom": 0.822}]
        crop, msg, path = planck.zoom_frame(W, H, 1.25, band, rows, tags, 63.0, 3.0)
        self.assertEqual(crop[1], 86)                                    # 护脸
        self.assertIn("frame", msg)
        self.assertIsNone(path)                                          # 一个取样：不摇
        crop, msg, _ = planck.zoom_frame(W, H, 1.25, band, rows, tags, 63.0, 3.0, "text")
        self.assertGreaterEqual(crop[1], 104)                            # 护字：(592−y)×1.25 ≤ 609
        self.assertIn("切掉", msg)
        tags = [{"t": 64.0, "keep": 0.2, "text_bottom": 0.7}]          # 两样都保得住：不提示
        crop, msg, _ = planck.zoom_frame(W, H, 1.25, band, rows, tags, 63.0, 3.0)
        self.assertIsNone(msg)
        self.assertLessEqual((0.7 * H - crop[1]) * 1.25, band + rows[0])

    def test_zoom_path_follows_slowly(self):
        """人往前倾、纸往下走：前一秒脸高（裁框要高）、后几秒纸低（裁框要低）——连成一条慢摇的路径，不跳。"""
        W, H, band, rows = 1280, 720, 606, (3, 69)
        tags = [{"t": 60.0, "keep": 0.06, "text_bottom": 0.70}, {"t": 61.0, "keep": 0.09, "text_bottom": 0.77},
                {"t": 62.0, "keep": 0.16, "text_bottom": 0.80}, {"t": 63.0, "keep": 0.16, "text_bottom": 0.82}]
        crop, msg, path = planck.zoom_frame(W, H, 1.25, band, rows, tags, 60.0, 3.0)
        self.assertIsNotNone(path)
        ys = [y for _, y in path]
        self.assertLessEqual(ys[0], 0.06 * H)                            # 开头不切脸
        self.assertTrue(all(abs(b - a) <= planck.ZOOM_SLEW * 1.0 + 2 for a, b in zip(ys, ys[1:])))
        self.assertGreaterEqual(ys[-1], 0.82 * H - 609 / 1.25 - 2)       # 后面纸不被压
        e = planck.zoom_y_expr(path, 25.0)
        self.assertTrue(e.startswith("'") and e.endswith("'") and "n/25.0" in e)

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_unsub_erases_old_subtitle(self):
        """换景别放大前擦原字幕：白字擦掉后，那一块的颜色接近周围底色。"""
        tmp = tempfile.mkdtemp()
        try:
            src = os.path.join(tmp, "band.png")
            w, pad, bh = 320, 24, 60
            text = f"between(Y,{pad}+28,{pad}+31)*between(X,100,220)+between(X,160,163)*between(Y,{pad}+18,{pad}+44)"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x6a4a30:s={w}x{pad + bh}",
                            "-frames:v", "1", "-vf", f"format=yuv444p,geq=lum='if({text},235,lum(X,Y))':cb='cb(X,Y)':cr='cr(X,Y)'",
                            src], check=True)
            out = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-filter_complex",
                                  f"{planck.unsub(w, bh, (0, bh), pad)},format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                                 capture_output=True).stdout
            self.assertEqual(len(out), w * bh)
            bg = out[5 * w + 10]
            self.assertLess(max(out), bg + 25)                           # 原来 235 的白字没了
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_key_ignores_card_edge_reaching_into_band(self):
        """黄纸下沿斜着伸进字幕带：旧规则把它截成细楔子当字叠回（盲评 63–65 秒残影）；新规则连上方 pad 行认大块。"""
        tmp = tempfile.mkdtemp()
        try:
            src = os.path.join(tmp, "strip.png")
            w, pad, bh = 320, 24, 60
            # 黄纸：从上面伸下来，下沿斜着（左低右高），在字幕带里只剩一条越来越细的边；白字：细笔画
            expr = (f"if(lt(Y,{pad}+6-X/40),1,0)")
            text = f"if(between(Y,{pad}+30,{pad}+33)*between(X,200,300)+between(X,250,253)*between(Y,{pad}+22,{pad}+50),1,0)"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x404040:s={w}x{pad + bh}",
                            "-frames:v", "1", "-vf",
                            f"format=yuv444p,geq=lum='if({text},235,if({expr},200,lum(X,Y)))':"
                            f"cb='if({text},128,if({expr},40,128))':cr='if({text},128,if({expr},150,128))'", src],
                           check=True)

            def mask(p):
                out = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-filter_complex",
                                      f"format=yuv444p,{planck.sub_mask(w, bh, (0, bh), p)}" if p else
                                      f"crop={w}:{bh}:0:{pad},format=yuv444p,{planck.sub_mask(w, bh, (0, bh))}",
                                      "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
                return out
            old, new = mask(0), mask(pad)
            card = lambda m: sum(1 for i, v in enumerate(m) if v > 127 and i % w < 150)   # noqa: E731  左半边只有黄纸
            text_px = lambda m: sum(1 for i, v in enumerate(m) if v > 127 and i % w >= 200)  # noqa: E731
            self.assertGreater(card(old), 0)          # 旧规则：纸边被当成字（复现残影）
            self.assertEqual(card(new), 0)            # 新规则：不抠
            self.assertGreater(text_px(new), 300)     # 字还在
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_flower_idea_from_original_words(self):
        ws = words(("是开始试探性的拍视频", 40.0, 43.0, "，"), ("有没有什么办法能让普通人迅速解决对着镜头说话的问题", 43.3, 49.0, "。"))
        ar = aroll_of(ws, 52.0)
        g = planck.suggest([40.0, 50.0], ar["sentences"], {"hook": []}, [], [{"t": 45.0, "label": "没大脸"}], ws)
        f = g["flower"]
        self.assertIsNone(f["text"])                                     # 模型没挑：只给句子和时间点
        self.assertTrue(42.0 <= f["at"] <= 48.0)
        self.assertIn("迅速解决", f["phrase"])
        plan = {"hook": [], "g1_ideas": [{"at": 44.0, "text": "迅速解决对着镜头说话"}]}
        f = planck.suggest([40.0, 50.0], ar["sentences"], plan, [], [{"t": 45.0, "label": "没大脸"}], ws)["flower"]
        self.assertEqual(f["text"], "迅速解决对着镜头说话")
        plan["g1_ideas"][0]["text"] = "快速搞定镜头恐惧"                    # 不是原话：不收
        f = planck.suggest([40.0, 50.0], ar["sentences"], plan, [], [{"t": 45.0, "label": "没大脸"}], ws)["flower"]
        self.assertIsNone(f["text"])
        self.assertIn("原话", f["bad"])
        g = planck.suggest([40.0, 50.0], ar["sentences"], {"hook": []}, ["F02"], None, ws)
        self.assertNotIn("flower", g)                                    # 有素材可切：不出花字建议

    def test_report_gap_line_names_words_and_edit_plan(self):
        x = {"from": 41.3, "to": 50.4, "text": "x", "suggest": "弹花字",
             "flower": {"at": 44.0, "text": "迅速解决对着镜头说话", "phrase": "有没有什么办法能让普通人迅速解决对着镜头说话的问题"}}
        line = planck.gap_line(x)
        for must in ("「迅速解决对着镜头说话」", "44 秒", "yiya-13-edit-plan", "没有替你加字"):
            self.assertIn(must, line)
        x["flower"]["text"] = None
        self.assertIn("挑 4–8 个最关键的字", planck.gap_line(x))


class EndToEndTest(unittest.TestCase):
    def ff(self, *args):
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error"] + list(args), check=True)

    def test_prep_check_render_verify(self):
        d = tempfile.mkdtemp()
        fd = os.path.join(d, "foot")
        os.makedirs(fd)
        ar = os.path.join(d, "koubo.mp4")
        self.ff("-f", "lavfi", "-i", "color=c=gray:s=320x240:r=25:d=12", "-f", "lavfi", "-i",
                "sine=frequency=300:d=12", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", ar)
        self.ff("-f", "lavfi", "-i", "testsrc2=s=180x320:r=25:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                os.path.join(fd, "v.mp4"))                                             # 竖屏
        self.ff("-f", "lavfi", "-i", "mandelbrot=s=320x240:r=25", "-t", "6", "-c:v", "mpeg4", os.path.join(fd, "m.mp4"))
        wj = os.path.join(d, "words.json")
        json.dump({"words": words(("为什么说不好", 0.2, 3.0, "？"), ("就像画圆画方", 3.6, 7.0, "。"),
                                  ("今天教你办法", 7.6, 11.5, "。"))}, open(wj, "w"))
        work = os.path.join(d, "w")
        before = {p: open(p, "rb").read() for p in [ar] + [os.path.join(fd, f) for f in os.listdir(fd)]}
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "assemble.py"), "prep", ar, fd, "--out", work,
                            "--words", wj], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        todo = json.load(open(os.path.join(work, "footage_index.todo.json")))
        fixes = {os.path.basename(c["file"]): " ".join(c["fixes"]) for c in todo["clips"]}
        self.assertIn("竖", fixes["v.mp4"])
        self.assertIn("H.264", fixes["m.mp4"])
        for c in todo["clips"]:
            c["origin"] = "自拍"
            for s in c["segments"]:
                s["desc"] = "测试画面"
        json.dump(todo, open(os.path.join(work, "footage_index.json"), "w"))
        plan = json.load(open(os.path.join(work, "edit_plan.todo.json")))
        vid = next(c["id"] for c in todo["clips"] if c["file"].endswith("v.mp4"))
        plan["cta"] = []
        ok = "合成测试口播没有人脸"  # 合成画面没有人脸，口播标签是「没大脸」：放行走 cover_ok
        plan["broll"] = [{"line": "s02", "cue": "画圆", "clip": vid, "in": 0.5, "dur": 2.0, "relevance": "说明",
                          "reason": "测试画面", "cover_ok": ok}]
        plan["zoom"] = [{"line": "s03", "cue": "今天", "dur": 2.0, "scale": 1.3, "reason": "换景别", "cover_ok": ok}]
        json.dump(plan, open(os.path.join(work, "edit_plan.json"), "w"))
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "assemble.py"), "render", work],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        g = json.load(open(os.path.join(work, "v1", "verify.json")))
        self.assertTrue(g["G3"]["pass"], g["G3"])      # 声音只来自口播，时长不变
        self.assertTrue(g["G7"]["pass"], g["G7"])
        self.assertTrue(g["G8"]["pass"], g["G8"])
        self.assertTrue(os.path.isfile(os.path.join(work, "final_v1.mp4")))
        self.assertTrue(all(open(p, "rb").read() == b for p, b in before.items()))  # 原文件没动
        shutil.rmtree(d)

    def test_burned_subs_kept_and_full_resolution(self):
        """口播底部有「字幕」（这里用 cellauto 的黑白格当笔画）：检测到 → B-roll/换景别铺满、字幕带压暗、原字幕抠出叠回（G9）、
        草稿没有字幕轨、有原字幕带轨；成片尺寸等于口播（回归：auto-editor 多素材渲染曾把 1280×720 缩成 720×404）。"""
        d = tempfile.mkdtemp()
        fd = os.path.join(d, "foot")
        os.makedirs(fd)
        ar = os.path.join(d, "koubo.mp4")
        self.ff("-f", "lavfi", "-i", "color=c=0x404850:s=960x540:r=25:d=12", "-f", "lavfi", "-i",
                "cellauto=s=480x28:rule=110:rate=25", "-f", "lavfi", "-i", "sine=frequency=300:d=12",
                "-f", "lavfi", "-i", "testsrc2=s=480x300:r=25",  # 上方要有图案，换景别才看得出变化
                "-filter_complex", "[0][3]overlay=240:60:shortest=1[t];[t][1]overlay=240:478:shortest=1[v]",
                "-map", "[v]", "-map", "2:a",
                "-t", "12", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", ar)
        self.ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                os.path.join(fd, "h.mp4"))
        wj = os.path.join(d, "words.json")
        json.dump({"words": words(("为什么说不好", 0.2, 3.0, "？"), ("就像画圆画方", 3.6, 7.0, "。"),
                                  ("今天教你办法", 7.6, 11.5, "。"))}, open(wj, "w"))
        work = os.path.join(d, "w")
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "assemble.py"), "prep", ar, fd, "--out", work,
                            "--words", wj], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(work, "aroll.json")) as f:
            subs = json.load(f)["subs"]
        self.assertTrue(subs["found"], subs)
        self.assertTrue(440 <= subs["y0"] < 478, subs)
        with open(os.path.join(work, "footage_index.todo.json")) as f:
            todo = json.load(f)
        for c in todo["clips"]:
            c["origin"] = "自拍"
            for sg in c["segments"]:
                sg["desc"] = "测试画面"
        with open(os.path.join(work, "footage_index.json"), "w") as f:
            json.dump(todo, f)
        with open(os.path.join(work, "edit_plan.todo.json")) as f:
            plan = json.load(f)
        self.assertEqual(plan["subs_band"], {"y0": subs["y0"]})
        plan["cta"] = []
        ok = "合成测试口播没有人脸"
        plan["broll"] = [{"line": "s02", "cue": "画圆", "clip": "F01", "in": 0.5, "dur": 2.0, "relevance": "说明",
                          "reason": "测试画面", "cover_ok": ok}]
        plan["zoom"] = [{"line": "s03", "cue": "今天", "dur": 2.0, "scale": 1.3, "reason": "换景别", "cover_ok": ok}]
        with open(os.path.join(work, "edit_plan.json"), "w") as f:
            json.dump(plan, f)
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "assemble.py"), "render", work],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(work, "v1", "verify.json")) as f:
            g = json.load(f)
        self.assertTrue(g["G9"]["pass"], g["G9"])
        self.assertTrue(g["G7"]["pass"], g["G7"])
        self.assertTrue(all(row["seen"] for row in g["G1"]["plan_changes"]), g["G1"])
        info = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                               "-of", "csv=p=0", os.path.join(work, "final_v1.mp4")], capture_output=True, text=True)
        self.assertEqual(info.stdout.strip(), "960,540")
        draft = os.path.join(work, "drafts", "koubo-v1", "draft_content.json")
        with open(draft) as f:
            types = [t["type"] for t in json.load(f)["tracks"]]
        self.assertEqual(types, ["video", "video", "video", "audio"])  # 没有字幕轨
        with open(os.path.join(work, "v1", "debug_v1.md")) as f:
            self.assertIn("没加识别字幕轨", f.read())
        with open(os.path.join(work, "report_v1.md")) as f:
            rep = f.read()
        self.assertNotIn("{", rep)                     # 学员版：没有 JSON
        self.assertNotIn(d, rep)                       # 也没有完整路径
        self.assertIn("暗底", rep)
        with open(os.path.join(work, "aroll.json")) as f:
            self.assertTrue(json.load(f)["tags"])      # 口播逐秒打了标签
        shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
