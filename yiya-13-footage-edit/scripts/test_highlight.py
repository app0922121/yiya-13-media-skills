#!/usr/bin/env python3
"""highlight.py / reframe.py / hlrender.py 的单元测试（不联网；需要 ffmpeg 或 osascript 的用 skipUnless）。
运行：python3 -I test_highlight.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import highlight as hl  # noqa: E402
import hlcaps  # noqa: E402
import hloverlay  # noqa: E402
import hlrender  # noqa: E402
import hlspeaker  # noqa: E402
import reframe  # noqa: E402

HAS_FF = bool(shutil.which("ffmpeg"))
HAS_OSA = bool(shutil.which("osascript"))


def words(*items):
    """items: (文字, 起, 止, 末尾标点)；字在区间里均分。"""
    out = []
    for text, s, e, p in items:
        step = (e - s) / len(text)
        for i, ch in enumerate(text):
            out.append({"t": ch, "s": round(s + i * step, 3), "e": round(s + (i + 1) * step, 3)})
        if p:
            out[-1]["p"] = p
    return out


class LinesTest(unittest.TestCase):
    def test_split_on_punct_and_pause(self):
        ln = hl.build_lines(words(("今天聊三个坑", 0, 2, "。"), ("第一个坑是停顿", 2.1, 4, ""), ("第二个坑", 4.5, 5.5, "。")))
        self.assertEqual([x["text"] for x in ln], ["今天聊三个坑。", "第一个坑是停顿", "第二个坑。"])
        self.assertTrue(ln[0]["end"])
        self.assertFalse(ln[1]["cont"])

    def test_long_line_hard_split_marked_cont_and_no_crumbs(self):
        ln = hl.build_lines(words(("一" * 95, 0, 30, "。")))
        self.assertTrue(all(len(x["text"]) >= 10 for x in ln))  # 不切出一两个字的碎行
        self.assertTrue(ln[0]["cont"])
        self.assertFalse(ln[-1]["cont"])
        self.assertEqual("".join(x["text"] for x in ln), "一" * 95 + "。")


class SnapTest(unittest.TestCase):
    def setUp(self):
        self.lines = hl.build_lines(words(
            ("上一个话题结束了", 0, 3, "。"),
            ("然后", 4.0, 4.4, "，"),
            ("创业最难的不是融资而是找到对的人", 4.7, 9, "。"),
            ("找错一个人代价是半年", 9.5, 12, "。"),
            ("那我们换个话题你怎么看出海", 13, 16, "？"),
        ))

    def test_weak_opener_skipped_when_paused(self):
        c, notes = hl.snap({"lines": [2, 4]}, self.lines)
        self.assertTrue(c["text"].startswith("创业"))
        self.assertTrue(any("然后" in n for n in notes))

    def test_weak_opener_kept_when_glued(self):
        ln = hl.build_lines(words(("上一句", 0, 1, "。"), ("然后创业最难的不是融资而是人", 2, 6, "。")))
        c, _ = hl.snap({"lines": [2, 2]}, ln)
        self.assertTrue(c["text"].startswith("然后"))  # 连着说没停顿：不硬切，交 H1 报
        self.assertEqual(hl.weak_start(c["text"]), "然后")

    def test_trailing_new_topic_question_dropped(self):
        c, notes = hl.snap({"lines": [3, 5]}, self.lines)
        self.assertFalse(c["text"].endswith("？"))
        self.assertEqual(c["line_range"], [3, 4])
        self.assertTrue(any("提问" in n for n in notes))

    def test_pad_stays_in_silence(self):
        c, _ = hl.snap({"lines": [3, 4]}, self.lines)
        self.assertGreater(c["s"], 4.4)   # 不吃进上一行最后一个字
        self.assertLess(c["e"], 13.0)     # 不吃进下一行第一个字
        self.assertLessEqual(4.7 - c["s"], hl.PAD_HEAD + 1e-6)

    def test_cont_boundary_extends(self):
        ln = hl.build_lines(words(("一" * 60, 0, 20, "。"), ("后面一句", 21, 22, "。")))
        cont_idx = next(x["n"] for x in ln if x["cont"])
        c, notes = hl.snap({"lines": [cont_idx + 1, cont_idx + 1]}, ln)
        self.assertEqual(c["line_range"][0], cont_idx)
        self.assertTrue(any("半句" in n for n in notes))

    def test_hook_must_be_inside_clip(self):
        c, notes = hl.snap({"lines": [3, 4], "hook": [5, 5]}, self.lines)
        self.assertIsNone(c["hook"])
        c, _ = hl.snap({"lines": [3, 4], "hook": [4, 4]}, self.lines)
        self.assertLess(c["hook"][0], 9.5)
        self.assertGreater(c["hook"][1], 12.0)

    def test_hook_equal_first_line_gives_no_hook_version(self):
        c, notes = hl.snap({"lines": [3, 4], "hook": [3, 3]}, self.lines)
        self.assertIsNone(c["hook"])

    def test_text_anchors_cut_inside_lines(self):
        ln = hl.build_lines(words(("先说按钮在哪里再看带钻石的是会员功能导不出来好我们看下一个", 0, 12, "。")))
        c, notes = hl.snap({"lines": [1, 1], "from_text": "带钻石的", "to_text": "导不出来"}, ln)
        self.assertEqual(hl.plain(c["text"]), "带钻石的是会员功能导不出来")
        c, notes = hl.snap({"lines": [1, 1], "from_text": "找不到的字"}, ln)
        self.assertTrue(any("找不到" in n for n in notes))

    def test_hook_text_picks_part_of_line(self):
        ln = hl.build_lines(words(("开场白", 0, 1, "。"), ("就是如果想让两段视频重叠应该怎么做呢", 2, 8, "？"),
                                  ("答案是画中画", 9, 11, "。")))
        c, _ = hl.snap({"lines": [1, 3], "hook": [2, 2], "hook_text": "如果想让两段视频重叠"}, ln)
        self.assertGreater(c["hook"][0], 2.5)   # 跳过了「就是」
        self.assertLess(c["hook"][1], 7.0)

    def test_bad_line_numbers(self):
        c, notes = hl.snap({"lines": [9, 99]}, self.lines)
        self.assertIsNone(c)


class RulesTest(unittest.TestCase):
    def test_refer_start(self):
        self.assertEqual(hl.refer_start("这个东西很好"), "这个")
        self.assertEqual(hl.refer_start("那第二点是"), "那第")
        self.assertIsNone(hl.refer_start("创业最难的是找人"))

    def test_weak_start_single_char_needs_punct(self):
        self.assertEqual(hl.weak_start("对，就是这样"), "对")
        self.assertIsNone(hl.weak_start("对于新人来说"))

    def test_dedupe_overlap(self):
        a, b = {"s": 0, "e": 40}, {"s": 30, "e": 70}
        self.assertAlmostEqual(hl.overlap(a, b), 0.25)

    def test_tiers(self):
        self.assertEqual(hl.tier(5 * 60)[0], (30, 60))
        self.assertEqual(hl.tier(24 * 60)[0], (35, 75))
        self.assertEqual(hl.tier(90 * 60)[0], (40, 90))

    def test_windows_cover_and_sentence_aligned(self):
        ws = []
        t = 0.0
        for k in range(60):
            ws += words((f"第{k}句话说完了", t, t + 2.5, "。"))
            t += 3.0
        ln = hl.build_lines(ws)
        win = hl.windows(ln, 6 * 60)
        self.assertGreater(len(win), 3)
        for w in win:
            self.assertTrue(30 * 0.8 <= w["e"] - w["s"] <= 60)

    def test_plan_dedupes_and_ranks(self):
        d = tempfile.mkdtemp()
        try:
            ws = []
            t = 0.0
            for k in range(40):
                ws += words((f"这是第{k}句完整的话", t, t + 2.5, "。"))
                t += 3.0
            json.dump({"meta": {"source": "/x.mp4", "sha256": "0", "duration": t}, "words": ws},
                      open(os.path.join(d, "words.json"), "w"))
            json.dump([], open(os.path.join(d, "windows.json"), "w"))
            json.dump({"clips": [{"lines": [1, 12], "scores": {"hook": 2}}, {"lines": [3, 14], "scores": {"hook": 5}},
                                 {"lines": [20, 32], "scores": {"hook": 1}}]}, open(os.path.join(d, "picks.json"), "w"))
            p = hl.plan(d)
            self.assertEqual([c["pick"] for c in p["clips"]], [2, 3])  # 1 和 2 重叠 >25%，留分高的 2
            self.assertEqual([c["no"] for c in p["clips"]], [1, 2])
        finally:
            shutil.rmtree(d)


class ReframeTest(unittest.TestCase):
    def test_crop_size_and_clamp(self):
        self.assertEqual(reframe.crop_size(1280, 720, 9 / 16), (404, 720))
        self.assertEqual(reframe.crop_size(1280, 720, 3 / 4), (540, 720))
        self.assertEqual(reframe.clamp_x(10, 404, 1280), 0)
        self.assertEqual(reframe.clamp_x(1270, 404, 1280), 876)

    def test_follow_dead_zone_needs_confirm(self):
        cw = 400
        pos = reframe.follow([500, 520, 700, 500, 700, 710], cw)
        self.assertEqual(pos[:4], [500, 500, 500, 500])  # 一次偏离不挪
        self.assertEqual(pos[5], 710)                      # 连续两次偏离才挪

    def test_viterbi_no_lag_and_ignores_blips(self):
        share = [0.2] * 8 + [0.8] * 8                   # 第 8 桶起右边那位说话：前后都看，当场切过去，不滞后
        self.assertEqual(hlspeaker.viterbi(share, 0.25), [0] * 8 + [1] * 8)
        blip = [0.2] * 6 + [0.9] + [0.2] * 6            # 一桶的点头不切
        self.assertEqual(hlspeaker.viterbi(blip, 0.25), [0] * 13)

    def test_runs_merge_short_interjection(self):
        t = [(0, 1), (1, 2), (2, 2.3), (2.3, 4)]
        self.assertEqual(hlspeaker.runs(t, [0, 0, 1, 0]), [[0, 4, 0]])           # 0.3 秒的「对」不切
        self.assertEqual(hlspeaker.runs(t, [0, 0, 1, 1]), [[0, 2, 0], [2, 4, 1]])

    def test_voices_two_clusters_and_octave_error(self):
        low, high = [0.0, 1.0, -1.0, 0.5] * 5, [12.0, 13.0, 11.0, 12.5] * 5
        v = hlspeaker.voices(low + [12.0] + low + high + [0.0] + high)       # 两处倍频／半频错
        self.assertTrue(v["ok"])
        self.assertGreater(v["sep"], 10)
        self.assertEqual(v["labels"][20], 0)              # 低音段里的孤立高值被多数票纠回
        self.assertEqual(v["labels"][61], 1)
        self.assertFalse(hlspeaker.voices([0.0, 1.0, 2.0, 1.5] * 6)["ok"])   # 一个人：分不开

    def test_map_voices(self):
        m, _ = hlspeaker.map_voices([(1, 0.7)] * 5 + [(0, 0.35)] * 5)
        self.assertEqual(m, {1: 1, 0: 0})
        m, _ = hlspeaker.map_voices([(0, 0.8)] * 8)       # 只有一位说话：看占比偏哪边
        self.assertEqual(m, {0: 1, 1: 0})
        self.assertIsNone(hlspeaker.map_voices([(0, 0.5)] * 2)[0])

    def test_lag_report(self):
        exp = [[0, 2, 0], [2, 5, 1]]
        r = hlspeaker.lag_report(exp, lambda t: 0 if t < 3 else 1)          # 画面晚 1 秒才切
        self.assertEqual(r["switches"], 1)
        self.assertAlmostEqual(r["lags"][0], 1.0, delta=0.06)
        self.assertAlmostEqual(r["wrong"], 1.0, delta=0.11)
        self.assertEqual(hlspeaker.lag_report(exp, lambda t: 0 if t < 2 else 1)["wrong"], 0.0)

    def test_fit_top_puts_face_at_40_percent(self):
        top = reframe.fit_top([600, 560, 0, 0.5], 1080, 1920)
        fg_h = 560 * 1080 / 600
        self.assertAlmostEqual(top + 0.5 * fg_h, 0.40 * 1920, delta=2)
        self.assertEqual(reframe.fit_top([1280, 720, 0, None], 1080, 1920), int((1920 - 607.5) / 2))
        tall = reframe.fit_top([554, 568, 0, 0.67], 1080, 1440)  # 3:4 画面不够高：上沿可推出画外，最多裁 20%
        self.assertLess(tall, 0)
        self.assertGreaterEqual(tall, -0.2 * 568 * 1080 / 554 - 1)

    def test_usable_drops_faces_in_masked_bottom(self):
        self.assertEqual(reframe.usable([[0.1, 0.85, 0.1, 0.1]], 0.2), [])
        kept = reframe.usable([[0.3, 0.3, 0.3, 0.6]], 0.2)
        self.assertAlmostEqual(kept[0][3], 0.5)

    def test_safe_zone_face_inside(self):
        sp = [{"layout": "face", "crop": [404, 720], "units": [[0, 10, 438]],
               "samples": [{"t": 1, "faces": [[0.4, 0.2, 0.15, 0.3]]}]}]
        ok, tot, bad = reframe.safe_zone(sp, 1280, 720, 0.0, 1080, 1920)
        self.assertEqual((ok, tot), (1, 1))
        sp[0]["units"] = [[0, 10, 0]]  # 取景框在最左边，脸在框外
        ok, tot, bad = reframe.safe_zone(sp, 1280, 720, 0.0, 1080, 1920)
        self.assertEqual(ok, 0)
        self.assertIn("框外", bad[0])


class CaptionProofTest(unittest.TestCase):
    """2026-12-04 盲评：识别错字原样上屏（90%→0%、Product Hunt→parlichont）、按字数硬断词（不太适｜应）。"""

    def setUp(self):
        self._tok = hlcaps.tokens
        hlcaps.tokens = lambda texts: [[] for _ in texts]   # 单元测试不调系统分词

    def tearDown(self):
        hlcaps.tokens = self._tok

    def test_align_fix_keeps_times_and_lists_change(self):
        ws = words(("那剩下0%的想法是什么", 10, 12, "？"))
        chars, ch, why = hlcaps.align(ws, "那剩下90%的想法是什么")
        self.assertIsNone(why)
        self.assertEqual("".join(c["c"] for c in chars), "那剩下90%的想法是什么")
        self.assertEqual(chars[0]["s"], 10)
        self.assertAlmostEqual(chars[-1]["e"], 12, places=2)
        self.assertEqual(ch, [("剩下0%的想", "剩下90%的想")])

    def test_align_latin_replacement_and_breaks(self):
        ws = words(("就是上来先刷一波", 0, 2, ""), ("parlichont", 2, 3, ""))
        chars, ch, why = hlcaps.align(ws, "就是上来先刷一波｜Product Hunt")
        self.assertIsNone(why)
        self.assertEqual("".join(c["c"] for c in chars), "就是上来先刷一波Product Hunt")
        self.assertTrue(chars[7]["brk"])
        self.assertTrue(all(2 <= c["s"] <= 3 for c in chars[8:]))

    def test_align_blocks_rewrite(self):
        ws = words(("我觉得这个很好", 0, 2, ""))
        self.assertIsNone(hlcaps.align(ws, "我觉得这个很好而且大家都应该马上去试一试")[0])   # 字数差太多
        self.assertIsNone(hlcaps.align(ws, "完全换成别的意思了啊")[0])                       # 改得太多

    def test_moved_from_neighbour(self):
        self.assertTrue(hlcaps.moved_from_neighbour("那剩下", "那剩下90%的想法", "", "90%的想法就是"))
        self.assertIsNone(hlcaps.moved_from_neighbour("剩下0%", "剩下90%", "", "90%的想法就是"))

    def test_inside_word(self):
        toks = [[0, 2], [2, 2]]                       # 「不太」「适应」
        self.assertFalse(hlcaps.inside_word("不太适应", 2, toks))
        self.assertTrue(hlcaps.inside_word("不太适应", 3, toks))
        self.assertTrue(hlcaps.inside_word("Product Hunt", 8, []))   # 空格两边都是英文
        self.assertTrue(hlcaps.inside_word("90%的", 1, []))

    def test_auto_breaks_respect_words(self):
        t = "过去做市场的人大多数不太适应这个时代"
        toks = [[0, 2], [2, 1], [3, 2], [5, 1], [6, 1], [7, 3], [10, 2], [12, 2], [14, 2], [16, 2]]
        for b in hlcaps.auto_breaks(t, toks):
            self.assertFalse(hlcaps.inside_word(t, b, toks))
        out = hlcaps.with_breaks(t, hlcaps.auto_breaks(t, toks))
        self.assertTrue(all(hlcaps.CAP_MIN <= hlcaps.width(x) <= hlcaps.CAP_MAX for x in out.split("｜")))

    def test_build_h9_states(self):
        draft = {"draft": "k", "clips": [{"no": 1, "lines": [
            {"id": "1-01", "n": 1, "orig": "那剩下0%的想法是什么", "punct": "那剩下0%的想法是什么？", "ocr": ""}], "ocr": None}]}
        ws = words(("那剩下0%的想法是什么", 10, 12, "？"))
        clip = {"s": 10, "e": 12}
        r = hlcaps.build({"draft": draft, "proof": None}, 1, lambda n: ws)
        self.assertEqual(hlcaps.h9(r, "", clip)[0], "❌")                     # 没校对直接 ❌
        proof = {"draft": "k", "lines": {"1-01": {"text": "那剩下90%的想法是什么", "unsure": []}}}
        r = hlcaps.build({"draft": draft, "proof": proof}, 1, lambda n: ws)
        st, why, _ = hlcaps.h9(r, "那剩下90%的想法是什么", clip)
        self.assertIn("改 1 处", why)
        self.assertEqual(st, "⚠")                                             # 没有原片字幕：数字请人核
        r = hlcaps.build({"draft": draft, "proof": dict(proof, draft="old")}, 1, lambda n: ws)
        self.assertEqual(hlcaps.h9(r, "", clip)[0], "❌")                     # plan 改过区间：要重新校对
        r = hlcaps.build({"draft": draft, "proof": {"draft": "k", "lines": {}}}, 1, lambda n: ws)
        self.assertIn("没校对的行", hlcaps.h9(r, "", clip)[1])

    def test_h9_against_burned_subtitles(self):
        draft = {"draft": "k", "clips": [{"no": 1, "lines": [
            {"id": "1-01", "n": 1, "orig": "那剩下0%的想法是什么", "punct": "那剩下0%的想法是什么", "ocr": ""}],
            "ocr": {"ok": True, "entries": [{"s": 9.5, "e": 12.5, "text": "那剩下90%的想法是什么"}]}}]}
        ws = words(("那剩下0%的想法是什么", 10, 12, ""))
        clip = {"s": 10, "e": 12}
        proof = {"draft": "k", "lines": {"1-01": {"text": "那剩下0%的想法是什么"}}}
        r = hlcaps.build({"draft": draft, "proof": proof}, 1, lambda n: ws)
        st, why, mism = hlcaps.h9(r, "那剩下0%的想法是什么", clip)
        self.assertEqual(st, "❌")                                             # 数字和原片字幕对不上
        self.assertTrue(mism)
        st, why, _ = hlcaps.h9(r, "那剩下90%的想法是什么", clip)
        self.assertEqual(st, "✅")

    def test_diffs_ignore_edges_and_fillers(self):
        self.assertEqual(hlcaps.diffs("过去做市场的人", "就是我觉得过去做市场的人 我觉得"), [])
        self.assertEqual(hlcaps.diffs("但那个就是担心", "但那个担心"), [])
        d = hlcaps.diffs("我觉得下次AI行业", "我觉得SaaS AI行业")
        self.assertTrue(d and hlcaps.serious(d[0]))
        self.assertEqual(hlcaps.diffs("在Linkedln上", "在LinkedIn上"), [])  # OCR 把 I 认成 l 不算

    def test_seg_caps_merges_short_and_keeps_text(self):
        chars = [{"c": c, "s": i * 0.2, "e": (i + 1) * 0.2, "brk": False} for i, c in enumerate("是我整个就想法的可能性去判断要不要决定")]
        chars[10]["brk"] = chars[17]["brk"] = True     # 「…要不要决｜定」：单字行
        chars[-1]["brk"] = True
        caps = hlcaps.seg_caps(chars, 0, 4, 0)
        self.assertEqual("".join(c["text"] for c in caps), "是我整个就想法的可能性去判断要不要决定")
        self.assertTrue(all(hlcaps.width(c["text"]) >= hlcaps.CAP_MIN for c in caps))
        self.assertTrue(all(caps[i]["e"] <= caps[i + 1]["s"] + 1e-6 for i in range(len(caps) - 1)))

    def test_polish_joins_leftover_conjunction(self):
        caps = [{"text": "其实它就是表面的方法", "s": 0, "e": 2}, {"text": "但", "s": 2, "e": 2.2}, {"text": "比如说", "s": 2.2, "e": 3}]
        self.assertEqual([c["text"] for c in hlcaps.polish(caps)], ["其实它就是表面的方法", "但比如说"])

    def test_parse_display(self):
        d = hlcaps.parse_display("上来先刷 Product Hunt，然后｜去 Reddit")
        self.assertEqual("".join(c for c, _ in d), "上来先刷Product Hunt然后去Reddit")
        self.assertTrue(d[17][1])


class OverlayTest(unittest.TestCase):
    def test_title_lines(self):
        self.assertEqual(hloverlay.title_lines("出海第一坑｜上来先刷Product Hunt"), ["出海第一坑", "上来先刷Product Hunt"])
        self.assertEqual(hloverlay.title_lines("辍学创业担心风险吗"), ["辍学创业担心风险吗"])

    def test_overlay_off_and_h12(self):
        self.assertEqual(hloverlay.title_band({"overlay": False}, {"title": "x"}, 1080, 1920, "/nonexist"), ([], 0))
        self.assertIsNone(hloverlay.h12({"overlay": False}, {}, {}, "", [], "", [], ""))
        st, why = hloverlay.h12({}, {"title": "过去做市场的人不太适应这个时代"}, {}, "过去做市场的人不太适应这个时代", [], "认不出", [], "")
        self.assertEqual(st, "⚠")
        self.assertIn("没挂名字条", why)
        self.assertEqual(hloverlay.h12({}, {}, {"credit": "x"}, "一二三四五六七八九十一二三四五六七", [], "", [], "")[0], "❌")

    def test_name_tag_follows_on_screen_speaker(self):
        """第三轮盲评：主持人说话时身份条还写「小林 · 某公司创始人」。名字条只在画面上的人正在说话时挂这个人的名字。"""
        shown = [(0, 5, 0), (5, 12, 1), (12, 16, 0), (16, 20, None)]        # 画面：主持人(左) → 嘉宾(右) → 主持人特写 → 认不出
        voice = [(0, 4.8, 0), (5.1, 16, 1), (16, 20, 1)]                       # 声音：主持人 → 嘉宾一直说到 16 秒以后
        tags, react = hloverlay.tag_spans(shown, voice, {0: "主持人", 1: "小林 · 某公司创始人"})
        self.assertEqual([(t[0], t[2]) for t in tags], [(0, "主持人"), (5.1, "小林 · 某公司创始人")])
        self.assertLessEqual(tags[1][1] - tags[1][0], hloverlay.TAG_MAX)     # 每次开口最多 4 秒
        self.assertEqual(react, [(12, 16)])                                     # 原片反应镜头：画面是主持人在听，不挂名字
        tags, _ = hloverlay.tag_spans(shown, voice, {1: "小林"})                # 没写主持人名字：主持人说话时不挂
        self.assertEqual([t[2] for t in tags], ["小林"])

    def test_people_sides(self):
        meta = {"who": "小林 · 某公司创始人", "host": "某访谈节目 · 主持人"}
        lab, how = hloverlay.people(dict(meta, guest_side="right"), {}, {0: 50, 1: 40})
        self.assertEqual(lab, {1: "小林 · 某公司创始人", 0: "某访谈节目 · 主持人"})
        self.assertIn("指定", how)
        lab, how = hloverlay.people(meta, {}, {0: 20, 1: 90})                   # 没指定：嘉宾说得多（≥1.5 倍）才认，写明请核
        self.assertEqual(lab[1], "小林 · 某公司创始人")
        self.assertIn("推断", how)
        self.assertEqual(hloverlay.people(meta, {}, {0: 50, 1: 60})[0], {})    # 差不多：不猜
        self.assertEqual(hloverlay.people({"who": "小林", "guest_side": "left"}, {}, {})[0], {0: "小林"})  # 没写 host 不编

    def test_quote_must_be_original(self):
        text = "你本质是看你这个产品到底你的受众在哪儿那其实那上面不太会有你的用户"
        self.assertTrue(hloverlay.is_original("看你的受众在哪儿", text))
        self.assertFalse(hloverlay.is_original("先想清楚用户在哪", text))
        st, why = hloverlay.h12({}, {"title": "x"}, {"credit": "c", "quote": "先想清楚用户在哪"}, "x", [(0, 1, "小林")], "指定", [], text)
        self.assertEqual(st, "⚠")
        self.assertIn("不是原话", why)

    def test_info_lookup_and_terms(self):
        d = tempfile.mkdtemp()
        try:
            open(os.path.join(d, "interview.info.json"), "w").write(json.dumps({
                "title": "对话 小林", "description": "她用 Product Hunt 和 Reddit 做冷启动 https://x.com/a",
                "chapters": [{"start_time": 0, "title": "聊聊 Dora AI"}]}))
            self.assertTrue(hl.find_info(os.path.join(d, "interview_720.mp4")).endswith("interview.info.json"))
            t = hl.info_terms(hl.jload(os.path.join(d, "interview.info.json")))
            self.assertIn("Product Hunt", t)
            self.assertIn("Dora AI", t)
            self.assertFalse(any("x.com" in x for x in t))
        finally:
            shutil.rmtree(d)


@unittest.skipUnless(HAS_FF, "需要 ffmpeg")
class FFTest(unittest.TestCase):
    def test_measure_loudness(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "t.wav")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=4", "-af", "volume=-20dB", p])
            m = hlrender.measure(p)
            self.assertIsNotNone(m["I"])
            self.assertLess(m["I"], -15)
        finally:
            shutil.rmtree(d)

    def test_shots_detects_cut(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "v.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:s=320x180:d=2", "-f", "lavfi",
                            "-i", "color=blue:s=320x180:d=2", "-filter_complex", "[0][1]concat=n=2:v=1", p])
            sh = reframe.shots(p, 0, 4)
            self.assertEqual(len(sh), 2)
            self.assertAlmostEqual(sh[0][1], 2.0, delta=0.1)
        finally:
            shutil.rmtree(d)


@unittest.skipUnless(HAS_OSA and HAS_FF, "需要 macOS osascript")
class OsaTest(unittest.TestCase):
    def test_draw_text_png_has_alpha(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "a.png")
            font = reframe.draw_texts([{"text": "测试字幕", "out": p, "size": 60, "color": [1, 1, 1], "stroke": -6.0, "box": 0}],
                                      600, 120)
            self.assertTrue(os.path.getsize(p) > 0)
            self.assertTrue(font)
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", p],
                               capture_output=True, text=True)
            self.assertIn("a", r.stdout.strip())  # rgba：透明底
        finally:
            shutil.rmtree(d)

    def test_no_face_on_plain_frame(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "f.jpg")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=gray:s=640x360", "-frames:v", "1", p])
            faces, err = reframe.detect_faces([p])
            self.assertIsNone(err)
            self.assertEqual(faces, [[]])
        finally:
            shutil.rmtree(d)


class HookOrderTest(unittest.TestCase):
    def test_hook_move_is_default_and_copy_optional(self):
        import hlrender
        clip = {"hook": [20, 24], "s": 10, "e": 50}
        self.assertEqual(hlrender.hook_segs(clip), [[20, 24], [10, 20], [24, 50]])  # 课稿 L2463：剪出来挪到开头，正文不再出现
        self.assertEqual(hlrender.hook_segs(clip, move=False), [[20, 24], [10, 50]])
        self.assertEqual(hlrender.hook_segs({"hook": [5, 8], "s": 10, "e": 50}), [[5, 8], [10, 50]])  # 钩子在正文外
        self.assertEqual(hlrender.hook_segs({"hook": [10.1, 14], "s": 10, "e": 50}), [[10.1, 14], [14, 50]])  # 极短残段不留


class RenderVersionTest(unittest.TestCase):
    def test_next_ver_max_plus_one(self):
        import tempfile
        import hlrender
        d = tempfile.mkdtemp()
        os.mkdir(os.path.join(d, "render_v5"))
        self.assertEqual(hlrender.next_ver(d), 6)


class OpenCardTest(unittest.TestCase):
    """评测 clip1：起点落在原片章节过场卡上（问句前半在卡上），开头没人脸，H1–H10 都没报。"""
    def setUp(self):
        self.lines = hl.build_lines(words(
            ("你觉得一个创业公司想要招一个市场负责人", 0.2, 5.5, "，"),
            ("他们应该招一个什么样的人", 6.0, 8.5, "。"),
            ("过去做市场的人大多数不太适应这个时代", 9.0, 12.5, "。"),
        ) + [w for k in range(12) for w in words((f"第{k}句展开讲市场的人", 13 + k * 3, 15.5 + k * 3, "。"))])

    def test_moves_to_first_full_sentence_after_card(self):
        sn, _ = hl.snap({"lines": [1, 15]}, self.lines)
        new, notes = hl.after_card({"lines": [1, 15], "hook": [3, 3]}, sn, self.lines, card_end=5.8)
        self.assertTrue(hl.plain(new["text"]).startswith("过去做市场"))  # 卡后 L2 接着半句问话（上一行逗号）不算句首
        self.assertIsNone(new["hook"])                                     # 钩子就是新第一句：不另出钩子版
        self.assertIn("过场卡", notes[0])
        self.assertIn("keep_open", notes[0])

    def test_no_move_when_too_short(self):
        sn, _ = hl.snap({"lines": [1, 4]}, self.lines)
        new, notes = hl.after_card({"lines": [1, 4]}, sn, self.lines, card_end=5.8)
        self.assertIsNone(new)
        self.assertIn("H11", notes[0])

    def test_plan_calls_card_check_and_keep_open(self):
        calls = []
        orig = hl.check_open_cards
        hl.check_open_cards = lambda clips, lines, src: calls.append(len(clips))
        d = tempfile.mkdtemp()
        try:
            ws = [w for ln in self.lines for w in ln["words"]]
            json.dump({"meta": {"source": "/x.mp4", "sha256": "0", "duration": 60}, "words": ws},
                      open(os.path.join(d, "words.json"), "w"))
            json.dump([], open(os.path.join(d, "windows.json"), "w"))
            json.dump({"clips": [{"lines": [1, 15]}]}, open(os.path.join(d, "picks.json"), "w"))
            p = hl.plan(d)
            self.assertEqual(calls, [1])
            self.assertNotIn("_eb", p["clips"][0])
            self.assertNotIn("_pick", p["clips"][0])
        finally:
            hl.check_open_cards = orig
            shutil.rmtree(d)

    def test_is_card(self):
        thumb = [[[0.05, 0.6, 0.06, 0.08]]] * 3      # 章节卡角落的小头像
        talk = [[[0.3, 0.2, 0.3, 0.45]]] * 3
        self.assertTrue(reframe.is_card(thumb, 0.02, 0.2))
        self.assertFalse(reframe.is_card(talk, 0.02, 0.2))    # 有大脸：人只是没动，不是卡
        self.assertFalse(reframe.is_card(thumb, 0.6, 0.2))    # 画面在动：空镜／录屏，不当卡挪
        self.assertIsNone(reframe.is_card([None, [], []], 0.02, 0.2))  # 检测没跑起来：不判

    def test_open_check_h11(self):
        base = {"face": False, "face_err": None, "motion": 0.02, "rms": -20.0, "speech": True, "first": "你觉得"}
        self.assertEqual(hlrender.open_check(base)[1], "❌")                       # 过场卡
        self.assertIn("静态图卡", hlrender.open_check(base)[2])
        self.assertEqual(hlrender.open_check(dict(base, face=True, motion=0.5))[1], "✅")
        self.assertEqual(hlrender.open_check(dict(base, face=True, speech=False, rms=-60.0))[1], "❌")  # 有人没说话
        self.assertEqual(hlrender.open_check(dict(base, motion=0.8))[1], "❌")       # 没人脸（空镜）
        self.assertEqual(hlrender.open_check(dict(base, motion=0.8), faceless_source=True)[1], "⚠")  # 录屏本来没脸
        self.assertEqual(hlrender.open_check(dict(base, face=None, face_err="x"))[1], "⚠")


class LayoutFaceTest(unittest.TestCase):
    """评测第 3 条：picks.json 设 layout:"face" 不生效。原因：分屏里脸宽是 9:16 取景框的 113–149%，原逻辑不论指定什么都走放宽。"""
    def plan_with(self, face_w, force):
        og, od = reframe.grab_frames, reframe.detect_faces
        reframe.grab_frames = lambda src, times, tmp: ["x"] * len(times)
        reframe.detect_faces = lambda paths: ([[[0.45, 0.2, face_w, 0.5]] for _ in paths], None)
        try:
            return reframe.plan_shot("x", 0, 6, 1280, 720, 0.0, 9 / 16, force, None)
        finally:
            reframe.grab_frames, reframe.detect_faces = og, od

    def test_force_face_honoured_when_face_fits(self):
        sp = self.plan_with(0.24, None)       # 脸宽 307px ≈ 取景框 404 的 76%：默认放宽
        self.assertEqual(sp["layout"], "fit")
        sp = self.plan_with(0.24, "face")     # 指定 face 且脸装得下（≤90%）：照办
        self.assertEqual(sp["layout"], "face")

    def test_force_face_too_wide_says_why(self):
        sp = self.plan_with(0.40, "face")     # 脸宽 512px 比取景框还宽：硬裁会切脸，放宽并写明
        self.assertEqual(sp["layout"], "fit")
        self.assertIn("指定的 face 做不到", sp["why"])
        notes = hlrender.layout_notes({"layout": "face"}, {"layouts": ["fit"], "checks": [("H6", "❌", "")]})
        self.assertTrue(any("card" in n for n in notes) and any("H6 没过怎么办" in n for n in notes))

    def test_place_caps_upscale_and_centres(self):
        # 第三轮盲评：特写从 720p 放大到约 1.9 倍偏糊、右侧 130px 黑边没居中。现在放大 ≤1.5 倍、水平居中，
        # 只有脸右沿会进按钮区时才左移刚好够
        sp = [{"layout": "fit", "crop": [640, 524, 0, 0.7], "units": [[0, 5, 640, None, 1, 0.30, 0.80]]},
              {"layout": "fit", "crop": [640, 524, 0, 0.7], "units": [[5, 9, 0, None, 0, 0.26, 0.76]]}]
        k = reframe.place(sp)
        self.assertAlmostEqual(k * 1080 / 640, reframe.MAX_UP, places=2)       # 放大正好 1.5 倍
        self.assertEqual(sp[0]["k"], sp[1]["k"])
        self.assertAlmostEqual(sp[0]["units"][0][3], (1 - k) / 2, places=3)    # 居中
        self.assertEqual(sp[0]["units"][0][3], sp[1]["units"][0][3])           # 同一个左沿，画框不跳
        sp[0]["units"][0][6] = 0.96                                             # 右边那位脸贴右沿：左移刚好够
        reframe.place(sp)
        lf = sp[0]["units"][0][3]
        self.assertLess(lf, (1 - k) / 2)
        self.assertLessEqual(lf + 0.96 * k, reframe.R_LIM + 1e-3)
        face = [[0.64, 0.25, 0.34, 0.48]]
        sp[0]["samples"] = [{"t": 1, "faces": face}]
        sp[1]["samples"] = []
        self.assertEqual(reframe.safe_zone(sp, 1280, 720, 0.27, 1080, 1920)[0], 1)
        vf = reframe.video_filter("fit", 640, 1280, 720, 0.27, 1080, 1920, [640, 524, 0, 0.7], k, lf)
        self.assertIn("crop=640:524:640:0", vf)
        self.assertIn(f"scale={int(1080 * k) // 2 * 2}:-2", vf)

    def test_place_widens_crop_and_converts_face(self):
        # 取景宽统一成「画面宽 / 1.5」与分屏一格中较窄的（640）：558 宽的特写放宽到 640，以脸为中心、不越格
        sp = [{"layout": "fit", "crop": [558, 524, 0, 0.7], "units": [[0, 5, 722, None, 1, 0.14, 0.89]], "panes": [(0, 640), (640, 1280)]},
              {"layout": "face", "crop": [294, 524], "units": [[5, 9, 500, None, None, None, None]], "why": "单人居中",
               "samples": [{"t": 6, "faces": [[0.42, 0.2, 0.12, 0.3]]}]}]
        reframe.place(sp, 1280, 1080, 720)
        self.assertEqual(sp[0]["crop"][0], 640)
        self.assertGreaterEqual(sp[0]["units"][0][2], 640)                       # 不越过中线带进另一个人
        self.assertEqual(sp[1]["layout"], "fit")                                 # 铺满裁切要放大 3.7 倍：改放宽
        self.assertIn("会糊", sp[1]["why"])
        self.assertLessEqual(sp[1]["k"] * 1080 / sp[1]["crop"][0], reframe.MAX_UP + 1e-3)

    def test_fit_top_respects_title_band(self):
        self.assertGreaterEqual(reframe.fit_top([640, 524, 0, 0.7], 1080, 1920, 0.9, 400), 400)
        ok, tot, bad = reframe.safe_zone([{"layout": "face", "crop": [404, 720], "units": [[0, 10, 438, None]],
                                           "samples": [{"t": 1, "faces": [[0.4, 0.05, 0.2, 0.3]]}]}], 1280, 720, 0.0, 1080, 1920, 300)
        self.assertEqual(ok, 0)
        self.assertIn("标题带", bad[0])


class SplitShotTest(unittest.TestCase):
    """2026-12-04 盲评：分屏镜头开头、结尾对着不说话的那位（Y3 0–0.5s、Y1 末 1.5s、Y2 末 3s）。"""
    def run_split(self, speech, energy):
        og, od, om = reframe.grab_frames, reframe.detect_faces, reframe.mouth_motion
        reframe.grab_frames = lambda src, times, tmp: ["x"] * len(times)
        reframe.detect_faces = lambda paths: ([[[0.14, 0.3, 0.25, 0.43], [0.64, 0.29, 0.34, 0.44]] for _ in paths], None)
        reframe.mouth_motion = lambda *a, **k: energy
        try:
            return reframe.plan_shot("x", 0, 6, 1280, 720, 0.27, 9 / 16, None, None, {}, speech)
        finally:
            reframe.grab_frames, reframe.detect_faces, reframe.mouth_motion = og, od, om

    def test_voice_switch_at_first_word_and_panes(self):
        ws = [[0.1 + i * 0.25, 0.3 + i * 0.25, 0] for i in range(8)] + [[2.2 + i * 0.25, 2.4 + i * 0.25, 1] for i in range(14)]
        energy = [[1.0] * 24, [0.2] * 24]               # 嘴部帧差说是左边（主持人点头），声音说右边在讲：听声音
        sp = self.run_split({"words": ws, "map": {0: 0, 1: 1}, "sep": 11}, energy)
        self.assertEqual(sp["layout"], "fit")
        self.assertEqual([u[4] for u in sp["units"]], [0, 1])
        self.assertAlmostEqual(sp["units"][1][0], 2.1, delta=0.01)     # 第一个字前 0.1 秒切过去
        self.assertEqual(sp["crop"][0], 640)                            # 取景框 = 一格宽，不带进另一个人
        self.assertEqual([u[2] for u in sp["units"]], [0, 640])

    def test_energy_fallback_without_voice(self):
        energy = [[0.2] * 24, [1.0] * 24]
        sp = self.run_split({"words": [], "map": None, "why": "分不开"}, energy)
        self.assertEqual([u[4] for u in sp["units"]], [1])
        self.assertIn("嘴部动作", sp["why"])


class IdentityTest(unittest.TestCase):
    """第三轮盲评「给错说话人」查明是原片的反应镜头（单人镜头拍的是在听的主持人）。单人镜头按背景颜色认是哪一位。"""
    def test_identify_needs_clear_margin(self):
        shelf, window = [0.8, 0.2, 0.0, 0.0], [0.0, 0.1, 0.3, 0.6]
        panes = {0: shelf, 1: window}
        self.assertEqual(hlspeaker.identify([0.7, 0.3, 0.0, 0.0], panes)[0], 0)
        self.assertEqual(hlspeaker.identify([0.0, 0.2, 0.3, 0.5], panes)[0], 1)
        self.assertIsNone(hlspeaker.identify([0.4, 0.2, 0.15, 0.25], panes)[0])  # 两边都像一半：不认
        self.assertIsNone(hlspeaker.identify([0.7, 0.3, 0, 0], {0: shelf})[0])    # 没有分屏参照：不认

    def test_tag_people_marks_single_shots(self):
        og = hlspeaker.rgb_hist
        shelf, window = [1.0, 0.0], [0.0, 1.0]
        hlspeaker.rgb_hist = lambda src, t, box, bins=4: (shelf if box[0] == 0 and box[2] == 640 else window if box[0] == 640
                                                         else (shelf if t < 20 else window))
        try:
            plans = [[{"layout": "fit", "shot": [0, 10], "mid": 640, "panes": [(0, 640), (640, 1280)], "units": [[0, 10, 0, 0, 0]]},
                      {"layout": "fit", "shot": [10, 15], "units": [[10, 15, 0, 0, None]]},
                      {"layout": "fit", "shot": [30, 35], "units": [[30, 35, 0, 0, None]]}]]
            why = hlspeaker.tag_people(plans, "x", 1280, 720, 0.27)
        finally:
            hlspeaker.rgb_hist = og
        self.assertEqual([plans[0][1]["person"], plans[0][2]["person"]], [0, 1])
        self.assertEqual(plans[0][2]["units"][0][4], 1)
        self.assertIn("认出 2 个", why)
        self.assertIn("认不出", hlspeaker.tag_people([[{"layout": "fit", "shot": [0, 5], "units": [[0, 5, 0, 0, None]]}]], "x", 1280, 720, 0))


class SeamTest(unittest.TestCase):
    """第三轮盲评 Q1 17.3 秒跳剪：原片 1135.23 处自带跳剪，前一秒原片又从主持人特写切到分屏（同一个人两种大小）。"""
    def test_jump_cuts_finds_spike_not_motion_or_shot_cut(self):
        d = [(i / 30, 0.7 if i % 5 else 0.1) for i in range(90)]
        d[40] = (40 / 30, 5.4)      # 原片跳剪（前后 0.6–1.3）
        d[60] = (60 / 30, 2.6)      # 说话晃动，不算
        d[75] = (75 / 30, 85.0)     # 镜头切点：scdet 已经切开，不算
        self.assertEqual(reframe.jump_cuts(d, cuts=[2.5]), [round(40 / 30, 3)])

    def test_seam_joins(self):
        u = lambda a, b, who, shot: [a, b, "fit", 0, [640, 524], 0.9, 0.05, who, shot]
        units = [u(0, 13, 0, "A"), u(13, 16, 0, "B"), u(16, 20, 1, "B")]   # 主持人特写 → 分屏主持人 → 分屏嘉宾
        out, joins, n = hlrender.seam_joins(units, [14.0], base=5)
        self.assertEqual([(x[0], x[1]) for x in out], [(0, 13), (13, 14.0), (14.0, 16), (16, 20)])
        self.assertEqual(joins, {6: ("fade", hlrender.JUMP_FADE), 7: ("fade", hlrender.JUMP_FADE)})  # 同一人换机位＋跳剪；换人不叠化
        self.assertEqual(n, 1)

    def test_join_graph(self):
        fc, last = reframe.join_graph([30, 30, 30], {1: ("gap", 0.3), 2: ("fade", 0.2)}, 30)
        self.assertIn("tpad=stop_mode=clone:stop_duration=0.3000", fc)
        self.assertIn("xfade=transition=fade:duration=0.2000:offset=2.3000", fc)  # 1 秒＋停顿 0.3＋1 秒
        self.assertEqual(last, "[c2]")

    def test_h13_reports_reaction_shots(self):
        st, why = hlrender.h13([{"shot": [0, 5], "layout": "fit", "units": [[0, 5, 0, 0, 0]]}], [[0, 5]], {}, [(19.0, 23.1)])
        self.assertEqual(st, "⚠")
        self.assertIn("反应镜头", why)
        self.assertIsNone(hlrender.h13([{"shot": [0, 5], "layout": "fit", "units": []}], [[0, 5]], {}, []))


@unittest.skipUnless(HAS_FF, "需要 ffmpeg")
class JoinRenderTest(unittest.TestCase):
    def test_gap_adds_time_fade_does_not(self):
        d = tempfile.mkdtemp()
        try:
            src, out = os.path.join(d, "s.mp4"), os.path.join(d, "o.mkv")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=6", src])
            units = [[0, 1, "card", None, [320, 180], 1.0, None], [3, 4, "card", None, [320, 180], 1.0, None],
                     [4, 5, "card", None, [320, 180], 1.0, None]]
            reframe.render_units(src, units, out, 30, 180, 320, 320, 180, 0.0, None, {1: ("gap", 0.3), 2: ("fade", 0.2)})
            r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", out],
                               capture_output=True, text=True)
            self.assertEqual(int(r.stdout.strip()), 99)   # 3 秒 90 帧 ＋ 停顿 9 帧；叠化不加帧
        finally:
            shutil.rmtree(d)


@unittest.skipUnless(HAS_FF, "需要 ffmpeg")
class MotionTest(unittest.TestCase):
    def test_static_vs_moving(self):
        d = tempfile.mkdtemp()
        try:
            st, mv = os.path.join(d, "s.mp4"), os.path.join(d, "m.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=gray:s=320x180:d=2", st])
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:d=2", mv])
            self.assertLess(reframe.motion(st, 0, 2), reframe.STATIC_TH)
            self.assertGreater(reframe.motion(mv, 0, 2), reframe.STATIC_TH)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main(verbosity=1)
