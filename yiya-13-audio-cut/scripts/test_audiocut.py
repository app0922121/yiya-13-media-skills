#!/usr/bin/env python3
"""audiocut.py / mixlib.py 测试（不需要网络和语音识别；需要 ffmpeg 的用 skipUnless）。运行：python3 -I test_audiocut.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["YIYA_WORKSPACE"] = tempfile.mkdtemp()  # 不碰学员真实的工作区
import audiocut  # noqa: E402
import mixlib  # noqa: E402
import wordcut  # noqa: E402

HAS_FF = bool(shutil.which("ffmpeg"))
HAS_SAY = HAS_FF and bool(shutil.which("say"))  # RNNoise 会把「噪声做的假人声」当噪声去掉，降噪测试要真语音（Mac 自带 say）
FF = ["ffmpeg", "-nostdin", "-v", "error", "-y"]


def make(path, graph, d):
    subprocess.run(FF + ["-f", "lavfi", "-i", graph.format(d=d), "-ac", "1", "-ar", "48000", path], check=True)


class PureTest(unittest.TestCase):
    def test_speech_ranges_from_words_merges_short_gaps(self):
        w = [{"s": 0.5, "e": 1.0}, {"s": 1.2, "e": 2.0}, {"s": 3.0, "e": 3.5}, {"s": 6.0, "e": 7.0}]
        self.assertEqual(mixlib.speech_ranges(w, 1.5), [[0.5, 3.5], [6.0, 7.0]])  # 呼吸、句间 <1.5 秒不抬 BGM

    def test_speech_ranges_from_silences(self):
        r = mixlib.speech_ranges({"silences": [[0, 1.0], [4.0, 6.0], [6.5, 7.0], [9.0, 10.0]], "duration": 10.0}, 1.5)
        self.assertEqual(r, [[1.0, 4.0], [6.0, 9.0]])  # 0.5 秒的静音并进说话，2 秒的才算过渡
        r = mixlib.speech_ranges({"silences": [[0, 1.0], [4.0, 5.0]], "duration": 8.0}, 1.5)
        self.assertEqual(r, [[1.0, 8.0]])

    def test_speech_ranges_accepts_autoeditor_ms(self):
        self.assertEqual(mixlib.speech_ranges([{"start": 1000, "end": 2000}]), [[1.0, 2.0]])

    def test_envelope_shape(self):
        low = 10 ** (-7 / 20)
        env = mixlib.envelope([[2.0, 4.0]], 10.0, low, attack=0.08, release=0.5, fade_in=0.0, fade_out=0.0)
        r = mixlib.ENV_RATE
        self.assertAlmostEqual(env[int(3.0 * r)], low, places=3)             # 说话时压低
        self.assertAlmostEqual(env[int(2.0 * r)], low, places=2)             # 开口那一刻已经压到位（压下 80ms 提前做）
        self.assertAlmostEqual(env[int(1.9 * r)], 1.0, places=3)             # 压下之前不动
        self.assertGreater(env[int(4.25 * r)], low)                          # 抬起慢慢来
        self.assertLess(env[int(4.25 * r)], 1.0)
        self.assertAlmostEqual(env[int(4.6 * r)], 1.0, places=3)             # 500ms 后抬回过渡音量
        self.assertEqual(min(env), low)

    def test_envelope_fades(self):
        env = mixlib.envelope([], 10.0, 0.3, fade_in=0.5, fade_out=2.0)
        self.assertEqual(env[0], 0.0)
        self.assertAlmostEqual(env[-1], 0.0, places=3)                       # 课稿 L2605 BGM 渐弱收尾
        self.assertAlmostEqual(env[int(5 * mixlib.ENV_RATE)], 1.0)

    def test_targets(self):
        self.assertEqual(audiocut.TARGETS["podcast"], (-16.0, -1.0))
        self.assertEqual(audiocut.TARGETS["short"], (-14.0, -1.5))

    def test_models_shipped(self):
        for m in audiocut.MODELS.values():
            self.assertTrue(os.path.getsize(os.path.join(audiocut.HERE, "models", m)) > 200000, m)

    def test_bgm_needs_source_and_license(self):
        d = tempfile.mkdtemp()
        f = os.path.join(d, "m.wav")
        open(f, "wb").write(b"x")
        with self.assertRaises(SystemExit):
            audiocut.register_bgm(d, f, "", "")
        rec = audiocut.register_bgm(d, f, "自己做的", "自有")
        audiocut.register_bgm(d, f, "自己做的", "自有")  # 同一首只登记一次
        reg = json.load(open(os.path.join(d, "sources.json"), encoding="utf-8"))
        self.assertEqual(len(reg), 1)
        self.assertEqual(rec["kind"], "bgm")

    def test_deepfilter_only_when_on_path(self):
        old = os.environ.get("PATH", "")
        os.environ["PATH"] = tempfile.mkdtemp()
        try:
            with self.assertRaises(SystemExit):
                audiocut.denoise("x.wav", "y.wav", engine="deepfilter")
        finally:
            os.environ["PATH"] = old


@unittest.skipUnless(HAS_FF, "需要 ffmpeg")
class FfmpegTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        cls.voice = os.path.join(cls.d, "voice.wav")
        # 「说话」：2 秒有声、2 秒停（只有很轻的底噪）交替，共 16 秒；开头 1.5 秒安静
        make(cls.voice, "anoisesrc=d={d}:c=pink:a=0.25:r=48000,volume='if(gt(mod(t+0.5,4),2),1,0.004)':eval=frame", 16)
        cls.noisy = os.path.join(cls.d, "noisy.wav")
        subprocess.run(FF + ["-i", cls.voice, "-f", "lavfi", "-i", "anoisesrc=d=16:c=white:a=0.01:r=48000",
                             "-filter_complex", "[0][1]amix=inputs=2:normalize=0", "-ac", "1", cls.noisy], check=True)
        cls.bgm = os.path.join(cls.d, "bgm.wav")
        subprocess.run(FF + ["-f", "lavfi", "-i", "sine=f=220:d=6:r=48000", "-f", "lavfi", "-i", "sine=f=330:d=6:r=48000",
                             "-filter_complex", "[0][1]amix=inputs=2,volume=0.5", "-ac", "2", cls.bgm], check=True)

    def test_normalize_hits_target(self):
        for tgt, tp, ext in ((-16.0, -1.0, "wav"), (-14.0, -1.5, "m4a")):
            out = os.path.join(self.d, f"n{tgt}.{ext}")
            r = mixlib.normalize(self.voice, out, tgt, tp)
            self.assertLessEqual(abs(r["I"] - tgt), 1.0, r)
            self.assertLessEqual(r["TP"], tp, r)

    def test_normalize_peaky_falls_back_to_limiter(self):
        peaky = os.path.join(self.d, "peaky.wav")
        make(peaky, "anoisesrc=d={d}:c=pink:a=0.02:r=48000,volume='if(lt(mod(t,1),0.01),40,1)':eval=frame", 6)
        r = mixlib.normalize(peaky, os.path.join(self.d, "peaky_n.wav"), -16.0, -1.0)
        self.assertEqual(r["mode"], "gain+limiter")
        self.assertLessEqual(r["TP"], -1.0)

    def test_duck_mix_measured_gap(self):
        rngs = audiocut.voice_ranges(self.voice)
        self.assertGreaterEqual(len(rngs), 3)
        d = mixlib.duck_mix(self.voice, self.bgm, rngs, os.path.join(self.d, "mix.wav"), under_db=-12.0, gap_db=-5.0)
        self.assertGreaterEqual(d["under_measured_db"], 10.0, d)   # 说话段 BGM 至少低 10 dB（课稿 20–30% 换算 10.5–14）
        self.assertLessEqual(d["under_measured_db"], 14.5, d)
        self.assertLess(d["gap_measured_db"], d["under_measured_db"])  # 过渡时 BGM 抬起来

    def test_mix_end_to_end_registers_and_cleans_up(self):
        w = os.path.join(self.d, "mixwork")
        h = audiocut.sha(self.bgm)
        rep = audiocut.mix(self.voice, self.bgm, "ffmpeg 合成（测试）", "自制", work=w, target="short")
        self.assertTrue(rep["out"].endswith("mix_v1.m4a") and os.path.exists(rep["out"]))
        self.assertTrue(rep["pass"], rep["duck"])
        self.assertEqual(audiocut.sha(self.bgm), h)
        self.assertEqual(sorted(f for f in os.listdir(w) if f.endswith(".wav")), [])  # 中间 wav 已删
        self.assertEqual(json.load(open(os.path.join(w, "sources.json"), encoding="utf-8"))[0]["license"], "自制")
        self.assertTrue(audiocut.mix(self.voice, self.bgm, "x", "y", work=w)["out"].endswith("mix_v2.m4a"))  # 版本只增

    def test_envelope_units_on_real_audio(self):
        bursts = os.path.join(self.d, "bursts.wav")  # 0.3 秒有声、0.2 秒停，三下（模拟三个字）
        make(bursts, "sine=f=300:d={d}:r=48000,volume='if(lt(mod(t,0.5),0.3)*lt(t,1.5),0.5,0.0005)':eval=frame", 2)
        env = wordcut.envelope(bursts)
        us = wordcut.units(env, 0, 2, wordcut.floor_of(env))
        self.assertEqual(len(us), 3, us)
        self.assertAlmostEqual(us[1][0], 0.5, delta=0.03)

    @unittest.skipUnless(HAS_SAY, "需要 Mac 自带的 say 合成真语音")
    def test_denoise_lowers_floor_keeps_source(self):
        self._speech()
        h = audiocut.sha(self.noisy)
        out = os.path.join(self.d, "clean.wav")
        audiocut.denoise(self.noisy, out, "sh")
        before, idx = audiocut.noise_floor(self.noisy)
        after, _ = audiocut.noise_floor(out, idx)
        self.assertLess(after, before - 10)
        self.assertEqual(audiocut.sha(self.noisy), h)
        self.assertTrue(audiocut.lead_silence(self.noisy, before))  # 开头留了 1.5 秒静（课稿 L2233）

    def _speech(self):
        if hasattr(FfmpegTest, "speech"):
            return
        aiff = os.path.join(self.d, "s.aiff")
        subprocess.run(["say", "-o", aiff, "今天聊一聊新手剪口播最容易踩的三个坑。第一个坑，是把停顿全部删光。"], check=True)
        FfmpegTest.speech = os.path.join(self.d, "speech.wav")
        subprocess.run(FF + ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=1.5", "-i", aiff, "-filter_complex",
                             "[1]aresample=48000,aformat=channel_layouts=mono[s];[0][s]concat=n=2:v=0:a=1", "-ac", "1",
                             FfmpegTest.speech], check=True)
        FfmpegTest.noisy = os.path.join(self.d, "speech_noisy.wav")
        subprocess.run(FF + ["-i", FfmpegTest.speech, "-f", "lavfi", "-i", "anoisesrc=d=30:c=pink:a=0.02:r=48000",
                             "-filter_complex", "[0][1]amix=inputs=2:normalize=0:duration=first", "-ac", "1", FfmpegTest.noisy], check=True)

    @unittest.skipUnless(HAS_SAY, "需要 Mac 自带的 say 合成真语音")
    def test_clean_render_no_cut_versions_only_grow(self):
        self._speech()
        w = os.path.join(self.d, "work")
        audiocut.clean(self.noisy, w, no_cut=True)
        r1 = audiocut.render(w, "short", "m4a")
        r2 = audiocut.render(w, "podcast", "wav")
        self.assertTrue(r1["final"].endswith("final_v1.m4a") and r2["final"].endswith("final_v2.wav"))
        self.assertTrue(os.path.exists(r1["final"]))
        self.assertTrue(r1["pass"] and r2["pass"], (r1["loudness"], r2["loudness"]))
        self.assertTrue(audiocut.check(w, 1)["pass"])


def W(text, t0=0.0, step=0.2, gaps=None, punct=None):
    """造逐字识别结果：每字 step 秒；gaps={下标: 该字前面多停几秒}；punct={下标: 标点}。"""
    out, t = [], t0
    for k, ch in enumerate(text):
        t += (gaps or {}).get(k, 0.0)
        w = {"t": ch, "s": round(t, 3), "e": round(t + step, 3)}
        if punct and k in punct:
            w["p"] = punct[k]
        out.append(w)
        t += step
    return out


class WordFindTest(unittest.TestCase):
    def kinds(self, words):
        d, l = wordcut.find(words)
        return [(c["kind"], "".join(w["t"] for w in words[c["i"]:c["j"] + 1])) for c in d], [x["text"] for x in l]

    def test_filler_mid_sentence(self):
        d, _ = self.kinds(W("所以说呃大家的心态唔还有嗯"))
        self.assertEqual(d, [("语气声", "呃"), ("语气声", "唔"), ("语气声", "嗯")])

    def test_e_in_words_not_filler(self):
        d, _ = self.kinds(W("这是额外的名额"))
        self.assertEqual(d, [])
        d, _ = self.kinds(W("我额觉得"))
        self.assertEqual(d, [("语气声", "额")])

    def test_stutter_repeats_drop_first(self):
        d, _ = self.kinds(W("有这个非非同凡人"))
        self.assertIn(("说重了", "非"), d)
        d, _ = self.kinds(W("绝对是这个这个领域"))
        self.assertEqual(d, [("说重了", "这个")])
        d, _ = self.kinds(W("我觉得我觉得可以"))
        self.assertEqual(d, [("说重了", "我觉得")])

    def test_real_reduplication_kept(self):
        d, _ = self.kinds(W("等等我们讲讲往往大家研究研究看看"))
        self.assertEqual(d, [])

    def test_repeat_across_sentence_mark_not_stutter(self):
        d, _ = self.kinds(W("好的好的", punct={1: "。"}))
        self.assertEqual(d, [])

    def test_listen_words_only_listed(self):
        d, l = self.kinds(W("然后这个公司就是对吧那个"))
        self.assertEqual(d, [])
        self.assertEqual(l, ["然后", "这个", "就是", "对吧", "那个"])

    def test_ah_needs_pause(self):
        d, _ = wordcut.find(W("开会的人啊可以"))
        self.assertTrue(d and d[0].get("need_pause"))


def env_of(spans, total=4.0, floor=-65.0, loud=-25.0, dip=None):
    """造 10ms 包络：spans 内是发声；dip=[(秒, dB)] 在发声中间挖谷。"""
    e = [floor] * int(total / wordcut.WIN)
    for a, b in spans:
        for k in range(int(a / wordcut.WIN), int(b / wordcut.WIN)):
            e[k] = loud
    for t, db in dip or []:
        for k in range(int(t / wordcut.WIN) - 1, int(t / wordcut.WIN) + 2):
            e[k] = db
    return e


class WordLocateTest(unittest.TestCase):
    def test_units_split_on_dip(self):
        e = env_of([(0.5, 1.2)], dip=[(0.85, -40.0)])
        self.assertEqual(len(wordcut.units(e, 0, 4, -65.0)), 2)

    def test_snaps_to_silence_despite_asr_drift(self):
        # 真实声音：所 0.5–0.7 以 0.75–0.95 说 1.0–1.2 ｜停 0.4｜ 呃 1.6–1.9 ｜ 大 2.0–2.2 家 2.25–2.45
        e = env_of([(0.5, 0.7), (0.75, 0.95), (1.0, 1.2), (1.6, 1.9), (2.0, 2.2), (2.25, 2.45)])
        # 识别时间（照 podcast 第 114 秒那处实测的样子）：停顿算给了「呃」（早 470ms），「大」早 150–290ms
        ws = [{"t": t, "s": s, "e": e} for t, s, e in (("所", 0.5, 0.7), ("以", 0.75, 0.95), ("说", 1.0, 1.2), ("呃", 1.2, 1.85),
                                                       ("大", 1.85, 2.2), ("家", 2.2, 2.4))]
        loc = wordcut.locate(ws, 3, 3, e, -65.0)
        self.assertNotIn("why", loc)
        self.assertTrue(1.2 <= loc["cs"] <= 1.6 and 1.45 <= loc["cs"], loc)      # 刀口在停顿里，紧挨「呃」开头（±150ms）
        self.assertTrue(1.9 <= loc["ce"] <= 2.0, loc)                            # 不吃「大」
        self.assertLess(loc["dur"], wordcut.FILLER_MAX)

    def test_long_hum_not_filler(self):
        e = env_of([(0.5, 0.7), (0.8, 1.6), (1.7, 1.9)])
        ws = [{"t": "说", "s": 0.5, "e": 0.7}, {"t": "嗯", "s": 0.8, "e": 1.6}, {"t": "大", "s": 1.7, "e": 1.9}]
        self.assertIn("why", wordcut.locate(ws, 1, 1, e, -65.0))

    def test_glued_filler_not_cut(self):
        e = env_of([(0.5, 1.4)])  # 三个字连成一片、没有谷底：找不到干净的下刀点
        ws = [{"t": "说", "s": 0.5, "e": 0.8}, {"t": "呃", "s": 0.8, "e": 1.1}, {"t": "大", "s": 1.1, "e": 1.4}]
        self.assertIn("why", wordcut.locate(ws, 1, 1, e, -65.0))

    def test_ah_kept_without_pauses(self):
        e = env_of([(0.5, 0.7), (0.75, 0.95), (1.0, 1.2)])
        ws = [{"t": "人", "s": 0.5, "e": 0.7}, {"t": "啊", "s": 0.75, "e": 0.95}, {"t": "可", "s": 1.0, "e": 1.2}]
        self.assertIn("why", wordcut.locate(ws, 1, 1, e, -65.0, need_pause=True))
        e = env_of([(0.5, 0.7), (1.0, 1.2), (1.5, 1.7)])
        ws = [{"t": "人", "s": 0.5, "e": 0.7}, {"t": "啊", "s": 1.0, "e": 1.2}, {"t": "可", "s": 1.5, "e": 1.7}]
        self.assertNotIn("why", wordcut.locate(ws, 1, 1, e, -65.0, need_pause=True))

    def test_repeat_cut_keeps_second(self):
        # 照 podcast 第 93 秒「会这个这个领域」实测：真实发声块和识别时间（识别早 150–260ms）
        e = env_of([(0.5, 0.69), (0.88, 0.97), (0.99, 1.21), (1.29, 1.36), (1.40, 1.58), (1.60, 1.69), (1.71, 1.85)])
        ws = [{"t": t, "s": s, "e": e} for t, s, e in (("会", 0.468, 0.648), ("这", 0.648, 1.008), ("个", 1.008, 1.128),
                                                       ("这", 1.128, 1.488), ("个", 1.488, 1.548), ("领", 1.548, 1.728), ("域", 1.728, 1.848))]
        loc = wordcut.locate(ws, 1, 2, e, -65.0, kind="说重了")
        self.assertNotIn("why", loc)
        self.assertTrue(0.73 <= loc["cs"] <= 0.88 and 1.21 <= loc["ce"] <= 1.29, loc)  # 删第一遍「这个」，第二遍原样留着


class WordMathTest(unittest.TestCase):
    def test_subtract_and_map(self):
        cuts = [{"cs": 2.0, "ce": 2.5}, {"cs": 9.0, "ce": 9.5}]  # 第二刀落在整句删除里：不生效
        r = wordcut.subtract([[0.0, 5.0], [10.0, 12.0]], cuts)
        self.assertEqual(r, [[0.0, 2.0], [2.5, 5.0], [10.0, 12.0]])
        self.assertEqual(len(wordcut.applied([[0.0, 5.0], [10.0, 12.0]], cuts)), 1)
        self.assertAlmostEqual(wordcut.to_src(2.1, r), 2.6)
        self.assertAlmostEqual(wordcut.to_out(10.5, r), 5.0)

    def test_lost_chars(self):
        self.assertEqual(wordcut.lost_chars("所以说呃大家的心态", "所以说大家的心态"), 0)
        self.assertEqual(wordcut.lost_chars("会这个这个领域", "会这个领域", "这个"), 0)
        self.assertEqual(wordcut.lost_chars("所以说呃大家的心态", "所以大的心态"), 2)

    def test_removed_clip_heard_check(self):
        c = {"text": "这个", "kind": "说重了"}
        self.assertEqual(wordcut.extra_in_removed("这个", c), "")
        self.assertEqual(wordcut.extra_in_removed("这个理", c), "理")       # 实测：刀口晚了会认出下一个字
        self.assertEqual(wordcut.extra_in_removed("说", {"text": "呃", "kind": "语气声"}), "说")
        self.assertEqual(wordcut.extra_in_removed("", {"text": "呃", "kind": "语气声"}), "")


class JointCheckTest(unittest.TestCase):
    """2026-12-04 专业审 P0：每一个剪点（句级也算）前后 1 秒对字，句尾的「视频」被剪掉要能抓到。"""

    def setUp(self):
        self.src = W("平板电脑这个视频", 10.0, 0.2, punct={7: "。"}) + W("重说的废话", 12.0) + W("这个也是这个圆", 13.5)
        self.ph = autocut_phrases(self.src)
        self.real = wordcut._asr_text
        wordcut._asr_text = lambda *a, **k: None  # 不跑识别：只看整条识别那一路（单截识别失败时按整条判）

    def tearDown(self):
        wordcut._asr_text = self.real

    def run_joint(self, rngs, heard, drop=("p02",)):
        return wordcut.joint_checks(self.src, self.ph, set(drop), rngs, [], "x.wav", heard, tempfile.mkdtemp())

    def test_eaten_tail_caught(self):
        rngs = [[9.9, 11.0], [13.4, 15.0]]  # 段尾收早了：「视频」（11.2–11.6 秒）不在保留区间里
        heard = W("平板电脑这个", 0.0, 0.2) + W("这个也是这个圆", 1.2, 0.2)
        r = self.run_joint(rngs, heard)
        self.assertEqual(len(r), 1)
        self.assertFalse(r[0]["ok"], r)
        self.assertIn("视频", r[0]["expected"])
        self.assertGreaterEqual(r[0]["lost_full"], 2)

    def test_clean_cut_passes_and_dropped_phrase_not_expected(self):
        rngs = [[9.9, 11.8], [13.4, 15.0]]  # 只删了「重说的废话」
        heard = W("平板电脑这个视频", 0.0, 0.2) + W("这个也是这个圆", 2.0, 0.2)
        r = self.run_joint(rngs, heard)
        self.assertTrue(r[0]["ok"], r)
        self.assertNotIn("废话", r[0]["expected"])
        self.assertEqual(r[0]["level"], "句")

    def test_latin_run_counts_as_one(self):
        self.assertEqual(wordcut.lost_chars(wordcut._tok("聊一下webexWeat成立"), wordcut._tok("聊一下webex的Yeax成立")), 0)


def autocut_phrases(words):
    return wordcut.autocut.phrases_from(words)


class BgmNumbersTest(unittest.TestCase):
    def test_course_ratio_in_db(self):
        import math
        lo, hi = mixlib.BGM_UNDER_OK  # 课稿 L2384「主声音的 20%–30%」
        self.assertAlmostEqual(-20 * math.log10(0.30), lo, places=1)
        self.assertAlmostEqual(-20 * math.log10(0.20), hi, places=1)
        self.assertTrue(lo <= -mixlib.BGM_UNDER_DB <= hi)
        self.assertEqual(audiocut.mix.__defaults__[-2:], (mixlib.BGM_UNDER_DB, mixlib.BGM_GAP_DB))


class WordUndoTest(unittest.TestCase):
    def test_merged_numbering_and_undo(self):
        d = tempfile.mkdtemp()
        ph = [{"id": "p01", "text": "今天聊三个坑", "s": 0.0, "e": 3.0}, {"id": "p02", "text": "嗯", "s": 3.5, "e": 3.7},
              {"id": "p03", "text": "所以说呃大家", "s": 4.0, "e": 8.0}]
        json.dump({"meta": {}, "phrases": ph}, open(os.path.join(d, "candidates.json"), "w"))
        dec = {"drop": [{"id": "p02", "text": "嗯", "type": "语气词"}],
               "word_drop": [{"id": "w0001", "kind": "语气声", "s": 1.0, "cs": 1.0, "ce": 1.2, "ctx": "今天〔呃〕"},
                             {"id": "w0009", "kind": "语气声", "s": 5.0, "cs": 5.0, "ce": 5.3, "ctx": "所以说〔呃〕大家"}]}
        json.dump(dec, open(os.path.join(d, "decisions.json"), "w"))
        json.dump(dec, open(os.path.join(d, "decisions_v1.json"), "w"))
        json.dump({"ranges": [], "word_cuts": ["w0001", "w0009"]}, open(os.path.join(d, "cut_v1.ranges.json"), "w"))
        open(os.path.join(d, "cut_v1.wav"), "w").close()
        rows = wordcut.merged(dec, {p["id"]: p for p in ph})
        self.assertEqual([r["id"] for r in rows], ["w0001", "p02", "w0009"])  # 按时间合并编号
        wordcut.undo(d, [2, 3])
        after = json.load(open(os.path.join(d, "decisions.json")))
        self.assertEqual(after["drop"], [])
        self.assertEqual(after["word_keep"], ["w0009"])
        with self.assertRaises(SystemExit):
            wordcut.undo(d, [4])


class VersionNumberTest(unittest.TestCase):
    def test_next_n_max_plus_one(self):
        import tempfile
        d = tempfile.mkdtemp()
        for f in ("final_v1.m4a", "final_v4.wav", "clean_v9.wav"):
            open(os.path.join(d, f), "w").close()
        self.assertEqual(audiocut.next_n(d, "final"), 5)


if __name__ == "__main__":
    unittest.main()
