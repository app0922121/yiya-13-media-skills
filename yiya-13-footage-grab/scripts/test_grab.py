#!/usr/bin/env python3
"""footage-grab 测试（不联网、不需要 ffmpeg）：解析、句边界扩展、内网拒绝、登记校验、风险规则、素材库假响应。
运行：python3 -I test_grab.py"""
import argparse
import contextlib
import io
import json
import os
import re
import socket
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import findshow  # noqa: E402
import grab  # noqa: E402
import sources  # noqa: E402
import stock  # noqa: E402
from test_sources import *  # noqa: E402,F401,F403  登记表、风险规则表、交付必说、无 key 话术的测试放在 test_sources.py


def jload(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def jdump(obj, p):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f)


def fake_resolver(ip):
    return lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]


YT_ROLLING = """WEBVTT
Kind: captions
Language: zh

00:00:01.000 --> 00:00:03.000 align:start position:0%
今天聊三个坑<00:00:01.500><c>。</c>

00:00:03.000 --> 00:00:03.010
今天聊三个坑。

00:00:03.010 --> 00:00:06.000
今天聊三个坑。
第一个坑是

00:00:06.000 --> 00:00:08.000
第一个坑是
把停顿都删了。

00:00:08.300 --> 00:00:10.000
第二个坑，

00:00:10.100 --> 00:00:12.000
是留错了那一遍。
"""

SRT = """1
00:00:00,500 --> 00:00:02,000
大家好

2
00:00:02,000 --> 00:00:04,000
今天说剪辑
"""


class TimeTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(grab.parse_time("30:00"), 1800)
        self.assertEqual(grab.parse_time("1:02:03"), 3723)
        self.assertEqual(grab.parse_section("30:00-31:30"), (1800, 1890))
        self.assertEqual(grab.parse_section("12:30 到 13:10"), (750, 790))
        with self.assertRaises(ValueError):
            grab.parse_section("31:30-30:00")
        with self.assertRaises(ValueError):
            grab.parse_section("abc")


class UrlTest(unittest.TestCase):
    def test_rejects_private_and_loopback(self):
        for ip in ("10.0.0.5", "192.168.1.2", "127.0.0.1", "169.254.169.254", "172.16.3.3", "0.0.0.0"):
            with self.assertRaises(grab.GrabError) as cm:
                grab.check_url("https://evil.example.com/v", resolver=fake_resolver(ip))
            self.assertEqual(cm.exception.code, 7, ip)

    def test_rejects_localhost_scheme_and_ip_literal(self):
        for u in ("http://localhost:8080/x", "file:///etc/passwd", "ftp://a.com/x", "http://127.0.0.1/x",
                  "http://[::1]/x", "http://nas.local/v"):
            with self.assertRaises(grab.GrabError) as cm:
                grab.check_url(u, resolver=socket.getaddrinfo)
            self.assertEqual(cm.exception.code, 7, u)

    def test_fake_ip_from_proxy_allowed_for_domain_only(self):
        self.assertEqual(grab.check_url("https://www.youtube.com/watch?v=x", resolver=fake_resolver("198.18.0.7")),
                         "YouTube")
        with self.assertRaises(grab.GrabError):
            grab.check_url("http://198.18.0.7/x", resolver=fake_resolver("198.18.0.7"))

    def test_public_platforms(self):
        pub = fake_resolver("157.240.7.20")
        self.assertEqual(grab.check_url("https://www.bilibili.com/video/BV1xx411c7mD", resolver=pub), "B站")
        self.assertEqual(grab.check_url("https://b23.tv/abc", resolver=pub), "B站")
        self.assertEqual(grab.check_url("https://www.xiaoyuzhoufm.com/episode/6430c5b49361a4e7c3f2f928",
                                        resolver=pub), "小宇宙")

    def test_not_builtin_platforms_degrade_honestly(self):
        for u in ("https://v.douyin.com/abc/", "https://www.xiaohongshu.com/explore/1", "http://xhslink.com/a",
                  "https://channels.weixin.qq.com/x"):
            with self.assertRaises(grab.GrabError) as cm:
                grab.check_url(u, resolver=fake_resolver("1.1.1.1"))
            self.assertEqual(cm.exception.code, 4)
            self.assertIn("register", cm.exception.msg)
            self.assertIn("保存", cm.exception.msg)

    def test_paid_course_platform_refused(self):
        for u in ("https://appabc.h5.xiaoeknow.com/v/course/1", "https://www.dedao.cn/course/1",
                  "https://wx.zsxq.com/x", "https://www.udemy.com/course/x"):
            with self.assertRaises(grab.GrabError) as cm:
                grab.check_url(u, resolver=fake_resolver("1.1.1.1"))
            self.assertEqual(cm.exception.code, 5, u)


class SubsTest(unittest.TestCase):
    def test_rolling_vtt_dedup(self):
        cues = grab.parse_subs(YT_ROLLING)
        self.assertEqual([c["t"] for c in cues],
                         ["今天聊三个坑。", "第一个坑是", "把停顿都删了。", "第二个坑，", "是留错了那一遍。"])
        for a, b in zip(cues, cues[1:]):
            self.assertLessEqual(a["e"], b["s"])

    def test_srt(self):
        cues = grab.parse_subs(SRT)
        self.assertEqual(cues[0], {"s": 0.5, "e": 2.0, "t": "大家好"})

    def test_snap_extends_to_whole_sentence(self):
        cues = grab.parse_subs(YT_ROLLING)
        # 要 6.5–9.0：起点在「把停顿都删了」中间，前一条「第一个坑是」没收句 → 往前补；终点在「第二个坑，」→ 往后补到句号
        s, e, how = grab.snap_to_cues(cues, 6.5, 9.0)
        self.assertAlmostEqual(s, 3.0, places=2)    # 「第一个坑是」起点；留白不越过上一句结尾
        self.assertAlmostEqual(e, 12.25, places=2)  # 「是留错了那一遍。」结尾＋0.25 秒
        self.assertIn("整句", how)

    def test_snap_does_not_cross_finished_sentence(self):
        cues = grab.parse_subs(YT_ROLLING)
        s, e, _ = grab.snap_to_cues(cues, 1.2, 2.5)
        self.assertAlmostEqual(s, 0.85, places=2)
        self.assertAlmostEqual(e, 3.01, places=2)  # 不吞下一句（滚动字幕的重复条并进来了）

    def test_snap_no_punct_uses_cue_edges(self):
        cues = [{"s": 0, "e": 2, "t": "大家好"}, {"s": 2, "e": 5, "t": "今天说剪辑"}, {"s": 5, "e": 8, "t": "先说第一点"}]
        s, e, how = grab.snap_to_cues(cues, 3, 6)
        self.assertEqual((s, e), (2.0, 8.25))  # 尾部留 0.25 秒
        self.assertIn("没有标点", how)

    def test_snap_without_subs(self):
        self.assertEqual(grab.snap_to_cues([], 3, 6)[:2], (3, 6))

    def test_cues_in_shift(self):
        cues = grab.parse_subs(SRT)
        self.assertEqual(grab.cues_in(cues, 1.0, 3.0)[0], {"s": 0.0, "e": 1.0, "t": "大家好"})

    def test_choose_sub_never_wildcard(self):
        self.assertEqual(grab.choose_sub({"subtitles": {"zh": [], "en": []}}), ("zh", False))
        self.assertEqual(grab.choose_sub({"automatic_captions": {"en": [], "zh-Hans": [], "ja-orig": []}}),
                         ("ja-orig", True))
        self.assertEqual(grab.choose_sub({"automatic_captions": {"en": [], "zh-Hans": []}, "language": "zh-Hans"}),
                         ("zh-Hans", True))
        self.assertEqual(grab.choose_sub({}), (None, False))
        lang, _ = grab.choose_sub({"subtitles": {"en-US": []}})
        self.assertNotIn("*", lang)


class SilenceTest(unittest.TestCase):
    ERR = ("[silencedetect @ 0x1] silence_start: 1.2\n[silencedetect @ 0x1] silence_end: 2.0 | silence_duration: 0.8\n"
           "[silencedetect @ 0x1] silence_start: 9.5\n[silencedetect @ 0x1] silence_end: 10.1 | silence_duration: 0.6\n")

    def test_parse_and_snap(self):
        sil = grab.parse_silences(self.ERR)
        self.assertEqual(sil, [(1.2, 2.0), (9.5, 10.1)])
        s, e, how = grab.snap_to_silence(sil, 3.0, 8.0)
        self.assertEqual((s, e), (1.9, 9.65))
        self.assertIn("停顿", how)

    def test_no_silence_keeps_times(self):
        self.assertEqual(grab.snap_to_silence([], 3, 8)[:2], (3, 8))


class XiaoyuzhouTest(unittest.TestCase):
    def page(self, ep, og=""):
        nd = json.dumps({"props": {"pageProps": {"episode": ep}}})
        return f'<html><head>{og}</head><script id="__NEXT_DATA__" type="application/json">{nd}</script></html>'

    def test_free_episode(self):
        r = grab.xiaoyuzhou_episode(self.page({"title": "AI写作", "payType": "FREE", "duration": 3942,
                                               "enclosure": {"url": "https://media.xyzcdn.net/a.m4a"},
                                               "podcast": {"title": "创意玩具"}}))
        self.assertEqual(r["audio"], "https://media.xyzcdn.net/a.m4a")
        self.assertEqual(r["author"], "创意玩具")

    def test_paid_episode_refused(self):
        for ep in ({"payType": "PAY_EPISODE", "enclosure": {"url": "x"}}, {"isPrivateMedia": True}):
            with self.assertRaises(grab.GrabError) as cm:
                grab.xiaoyuzhou_episode(self.page(ep))
            self.assertEqual(cm.exception.code, 5)

    def test_og_audio_fallback(self):
        html = '<meta property="og:audio" content="https://media.xyzcdn.net/b.m4a"/><meta property="og:title" content="T"/>'
        self.assertEqual(grab.xiaoyuzhou_episode(html)["audio"], "https://media.xyzcdn.net/b.m4a")


class FetchGuardTest(unittest.TestCase):
    def test_cookies_need_consent_this_time(self):
        args = grab.build_parser().parse_args(["fetch", "https://www.youtube.com/watch?v=x",
                                                "--cookies-from-browser", "chrome"])
        with self.assertRaises(grab.GrabError) as cm:
            grab.fetch(args)
        self.assertEqual(cm.exception.code, 6)

    def test_next_version_only_increases(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "a.mp4")
        self.assertTrue(grab.next_version(p).endswith("a_v1.mp4"))
        open(os.path.join(d, "a_v1.mp4"), "w").close()
        self.assertTrue(grab.next_version(p).endswith("a_v2.mp4"))


PEXELS = {"videos": [
    {"id": 1, "url": "https://www.pexels.com/video/1/", "width": 1080, "height": 1920, "duration": 12,
     "user": {"name": "Ann", "url": "https://www.pexels.com/@ann"},
     "video_files": [{"link": "https://v/1-4k.mp4", "width": 2160, "height": 3840, "file_type": "video/mp4"},
                     {"link": "https://v/1-hd.mp4", "width": 1080, "height": 1920, "file_type": "video/mp4"},
                     {"link": "https://v/1-sd.mp4", "width": 540, "height": 960, "file_type": "video/mp4"}]},
    {"id": 2, "url": "https://www.pexels.com/video/2/", "width": 1080, "height": 1920, "duration": 3,
     "user": {"name": "Bob"}, "video_files": [{"link": "https://v/2.mp4", "width": 1080, "height": 1920}]},
]}
PIXABAY = {"hits": [
    {"id": 10, "pageURL": "https://pixabay.com/videos/id-10/", "tags": "coffee, cup", "duration": 8, "user": "cat",
     "user_id": 9, "videos": {"large": {"url": "", "width": 0, "height": 0},
                              "medium": {"url": "https://p/10m.mp4", "width": 1920, "height": 1080}}},
    {"id": 11, "pageURL": "https://pixabay.com/videos/id-11/", "tags": "coffee, ai generated", "duration": 9,
     "user": "dog", "user_id": 8, "videos": {"medium": {"url": "https://p/11m.mp4", "width": 1080, "height": 1920}}},
    {"id": 12, "pageURL": "https://pixabay.com/videos/id-12/", "tags": "latte", "duration": 7, "user": "eel",
     "user_id": 7, "videos": {"medium": {"url": "https://p/12m.mp4", "width": 1080, "height": 1920}}},
]}
COVERR = {"hits": [
    {"id": "abc", "title": "Coffee pour", "is_vertical": True, "max_width": 1080, "max_height": 1920, "duration": 10,
     "is_ai_generated": False, "urls": {"mp4_download": "https://c/abc.mp4"}},
    {"id": "prem", "is_premium": True, "urls": {"mp4": "https://c/p.mp4"}, "duration": 10},
    {"id": "ai1", "is_vertical": True, "max_width": 1080, "max_height": 1920, "duration": 10,
     "is_ai_generated": True, "urls": {"mp4": "https://c/ai.mp4"}},
]}


class StockTest(unittest.TestCase):
    def test_parsers(self):
        px = stock.parse_pexels(PEXELS)
        self.assertEqual(px[0]["file"]["url"], "https://v/1-hd.mp4")  # 长边最接近 1920，不拿 4K
        self.assertEqual(px[0]["author"], "Ann")
        pb = stock.parse_pixabay(PIXABAY)
        self.assertEqual(pb[0]["file"]["url"], "https://p/10m.mp4")
        self.assertTrue(pb[1]["ai"])
        cv = stock.parse_coverr(COVERR)
        self.assertEqual([c["id"] for c in cv], ["abc", "ai1"])  # 付费的剔掉
        self.assertTrue(cv[1]["ai"])

    def test_pick_filters_ai_short_and_prefers_portrait(self):
        cands = stock.parse_pexels(PEXELS) + stock.parse_pixabay(PIXABAY) + stock.parse_coverr(COVERR)
        got = stock.pick(cands, 5, "portrait", 5)
        ids = [(c["provider"], c["id"]) for c in got]
        self.assertNotIn(("pexels", "2"), ids)      # 3 秒太短
        self.assertNotIn(("pixabay", "11"), ids)    # AI 生成
        self.assertNotIn(("coverr", "ai1"), ids)
        self.assertEqual(ids[-1], ("pixabay", "10"))  # 横屏放最后补位
        self.assertTrue(got[-1]["needs_crop"])
        self.assertEqual({c["provider"] for c in got[:3]}, {"pexels", "pixabay", "coverr"})  # 几家轮流

    def test_record_attribution(self):
        c = stock.parse_pexels(PEXELS)[0]
        r = stock.record_for(c, "pour over coffee", "说到咖啡", "素材库", "抖音")
        self.assertIn("on Pexels", r["attribution"])
        self.assertIn("Ann", r["attribution"])
        self.assertIn("https://www.pexels.com/video/1/", r["attribution"])
        self.assertEqual(sources.risk(dict(r, file="x.mp4", grabbed_at="2026-12-03")), "绿")
        cv = stock.record_for(stock.parse_coverr(COVERR)[0], "coffee", "", "素材库", "")
        self.assertIn("Coverr", cv["attribution"])
        self.assertEqual(sources.risk(dict(cv, file="x.mp4", grabbed_at="2026-12-03")), "黄")  # 商用说法待核

    def args(self, out, **kw):
        a = dict(en="pour over coffee", zh="手冲咖啡", n=4, out=out, orientation="portrait", min_sec=5.0,
                 providers="pexels,pixabay,coverr", line="说到咖啡", purpose="素材库", publish_to="抖音")
        a.update(kw)
        return argparse.Namespace(**a)

    def test_no_keys_and_mixkit_page_changed_gives_manual_steps(self):
        old = {k: os.environ.pop(k, None) for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "COVERR_API_KEY")}
        try:  # 没有 key、学员同意用 Mixkit；网页改版解析不出 → 照实失败＋手动做法（不联网）
            res, code = stock.run_search(self.args(tempfile.mkdtemp(), providers="pexels,pixabay,coverr,mixkit"),
                                         http=lambda u: "<html>改版了</html>",
                                         dl=self.fail, prb=self.fail, hsh=self.fail)
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
        self.assertEqual(code, 3)
        self.assertIn("mixkit", res["providers"])
        self.assertTrue(any("网页结构可能变了" in e for e in res["errors"]))
        self.assertIn("pexels.com/zh-cn/search/videos", res["manual"])
        self.assertIn("mixkit.co/free-stock-video/discover/pour-over-coffee/", res["manual"])
        self.assertIn("register", res["manual"])

    def test_search_with_fake_responses_registers_each(self):
        calls = []

        def fake_get(url, headers=None):
            calls.append((url, headers))
            if "pexels" in url:
                self.assertEqual(headers, {"Authorization": "k1"})
                return PEXELS
            if "pixabay" in url:
                self.assertIn("key=k2", url)
                return PIXABAY
            self.assertEqual(headers, {"x-api-key": "k3"})
            self.assertIn("is_ai_generated", urllib_unquote(url))
            return COVERR

        def fake_dl(url, dst):
            with open(dst, "wb") as f:
                f.write(b"\0" * 20000)

        os.environ.update(PEXELS_API_KEY="k1", PIXABAY_API_KEY="k2", COVERR_API_KEY="k3")
        out = tempfile.mkdtemp()
        try:
            res, code = stock.run_search(self.args(out), get=fake_get, dl=fake_dl)
            self.assertEqual(code, 0)
            self.assertEqual(len(res["got"]), 4)
            rows = jload(os.path.join(out, "sources.json"))
            self.assertEqual(len(rows), 4)
            for r in rows:
                self.assertTrue(r["author"] and r["license"] and r["source_url"] and r["attribution"])
                self.assertEqual(r["license_checked"], stock.LICENSE_CHECKED)
            self.assertFalse(sources.check(os.path.join(out, "sources.json"),
                                           [os.path.join(out, g["file"]) for g in res["got"]]))
            n_pixabay = sum("pixabay" in u for u, _ in calls)
            stock.run_search(self.args(tempfile.mkdtemp()), get=fake_get, dl=fake_dl)
            res2, _ = stock.run_search(self.args(out, n=1), get=fake_get, dl=fake_dl)
            self.assertEqual(sum("pixabay" in u for u, _ in calls), n_pixabay * 2)  # 同一目录 24 小时内走缓存
        finally:
            for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "COVERR_API_KEY"):
                os.environ.pop(k, None)


def mk_card(vid, stamp=None):
    pv = (f"https://assets.mixkit.co/active_storage/video_items/{vid}/{stamp}/{vid}-video-360.mp4" if stamp
          else f"https://assets.mixkit.co/videos/{vid}/{vid}-360.mp4")
    return (f'<div class="item-grid__item"><div class="item-grid-card" data-algolia-analytics-object-id="video-{vid}">'
            f'<video src="{pv}" playsinline></video><a href="/free-stock-video/clip-{vid}/" '
            f'class="item-grid-video-player__overlay-link">Clip {vid}</a><h2 class="item-grid-card__title">'
            f'<a href="/free-stock-video/clip-{vid}/">Clip &amp; {vid}</a></h2></div></div>')


def mk_detail(vid, free=True, w=1080, h=1920):
    lic = "videoFree" if free else "videoRestricted"
    ld = json.dumps({"@graph": [{"@type": "VideoObject", "name": f"Clip {vid}", "duration": "PT0M14S",
                                 "license": f"https://mixkit.co/license/#{lic}"}]})
    return (f'<script type="application/ld+json">{ld}</script><a class="video-item-page__contributor-link" '
            f'data-test-id="x" href="/@mixkit/">'
            f'<label class="video-item__download-label"><input value="/free-stock-video/download/{vid}/?context=sidebar&amp;type=720p">'
            f'<span class="video-item__download-resolution">720x1280</span></label>'
            f'<label class="video-item__download-label"><input value="/free-stock-video/download/{vid}/?context=sidebar&amp;type=1080p">'
            f'<span class="video-item__download-resolution">{w}x{h}</span></label>')


class MixkitTest(unittest.TestCase):
    """Mixkit 无 key 源：全用假 HTML、假下载、假 ffprobe，不联网。"""

    def test_parse_search_detail_download(self):
        page = "<div class=item-grid>" + mk_card(1, 1700000000) + mk_card(2) + \
            '<div data-algolia-analytics-object-id="video-3">没有视频地址</div>'
        cs = stock.parse_mixkit_search(page)
        self.assertEqual([c["id"] for c in cs], ["1", "2"])
        self.assertEqual(cs[0]["page"], "https://mixkit.co/free-stock-video/clip-1/")
        self.assertEqual(cs[0]["title"], "Clip & 1")
        d = stock.parse_mixkit_detail(mk_detail(7))
        self.assertTrue(d["free"])
        self.assertEqual(d["author"], "Mixkit")
        self.assertEqual(d["duration"], 14)
        self.assertEqual(stock._best(d["downloads"])["url"],
                         "https://mixkit.co/free-stock-video/download/7/?context=sidebar&type=1080p")
        self.assertFalse(stock.parse_mixkit_detail(mk_detail(8, free=False))["free"])
        self.assertEqual(stock.parse_mixkit_download('<a href="https://assets.mixkit.co/x/7-video-1080.mp4">'),
                         "https://assets.mixkit.co/x/7-video-1080.mp4")

    def test_same_set_rules(self):
        a = {"preview": "https://assets.mixkit.co/active_storage/video_items/100343/1723061803/a.mp4", "hash": 0}
        b = {"preview": "https://assets.mixkit.co/active_storage/video_items/100345/1723061931/b.mp4", "hash": 2 ** 40 - 1}
        far = {"preview": "https://assets.mixkit.co/active_storage/video_items/100360/1723090000/c.mp4", "hash": 2 ** 40 - 1}
        self.assertTrue(stock.same_set(a, b))       # S1 同一批上传
        self.assertFalse(stock.same_set(a, far))    # 编号、时间都隔得远，画面也不同
        self.assertTrue(stock.same_set(b, far))     # S2 画面哈希一样
        self.assertFalse(stock.same_set({"preview": "", "hash": None}, {"preview": "", "hash": None}))

    def site(self, cards, details, dims, final_dims=None):
        """cards: [(id, stamp)]；details: {id: free}；dims: {id: (w,h)} 预览实测；final_dims 成片实测。"""
        calls = []

        def http(url):
            calls.append(url)
            if "/discover/" in url:
                return "<div class=item-grid>" + ("".join(mk_card(v, st) for v, st in cards) if "page=" not in url else "")
            if "/download/" in url:
                vid = url.split("/download/")[1].split("/")[0]
                return f'<a href="https://assets.mixkit.co/v/{vid}-video-1080.mp4">'
            vid = int(url.rstrip("/").rsplit("-", 1)[1])
            return mk_detail(vid, free=details.get(vid, True))

        def dl(url, dst):
            with open(dst, "w") as f:
                f.write(url)

        def prb(path):
            with open(path) as f:
                url = f.read()
            m = re.search(r"/(\d+)-(?:video-)?(360|1080)\.mp4$", url)
            vid, final = int(m.group(1)), m.group(2) == "1080"
            w, h = dims[vid]
            if final:  # 成片默认是预览的 3 倍（360x640 → 1080x1920）
                w, h = (final_dims or {}).get(vid, (w * 3, h * 3))
            return w, h, 14.0

        return http, dl, prb, calls

    def run_mk(self, http, dl, prb, n=3, hsh=lambda p: None, providers="pexels,pixabay,coverr,mixkit"):
        old = {k: os.environ.pop(k, None) for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "COVERR_API_KEY")}
        stock.MIXKIT_PAUSE_SAVED, stock.MIXKIT_PAUSE = stock.MIXKIT_PAUSE, 0
        out = tempfile.mkdtemp()
        a = argparse.Namespace(en="pour over coffee", zh="手冲咖啡", n=n, out=out, orientation="portrait",
                               min_sec=5.0, providers=providers, line="说到咖啡", purpose="素材库", publish_to="抖音")
        try:
            res, code = stock.run_search(a, get=self.fail, dl=dl, http=http, prb=prb, hsh=hsh)
        finally:
            stock.MIXKIT_PAUSE = stock.MIXKIT_PAUSE_SAVED
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
        return res, code, out

    def test_no_key_uses_mixkit_real_portrait_dedupe_license(self):
        cards = [(1, None), (100343, 1723061803), (100345, 1723061931), (4, None), (5, None), (6, None)]
        dims = {1: (640, 360), 100343: (360, 640), 100345: (360, 640), 4: (360, 640), 5: (360, 640), 6: (360, 640)}
        http, dl, prb, calls = self.site(cards, {4: False}, dims)
        res, code, out = self.run_mk(http, dl, prb)
        self.assertEqual(code, 0)
        self.assertIn("pour-over-coffee-vertical/", calls[0])  # 竖屏先搜带 vertical 的词
        self.assertEqual([g["file"] for g in res["got"]], ["mixkit-100343.mp4", "mixkit-5.mp4", "mixkit-6.mp4"])
        self.assertTrue(any("mixkit-4 不是 Free License" in x for x in res["notes"]))  # Restricted 跳过
        rows = jload(os.path.join(out, "sources.json"))
        for r in rows:
            self.assertEqual((r["platform"], r["license"], r["commercial"], r["license_checked"], r["method"]),
                             ("Mixkit", "Mixkit Stock Video Free License", "可", stock.MIXKIT_CHECKED, "网页（无 key）"))
            self.assertEqual(r["risk"], "绿")
            self.assertIn("ffprobe 实测 1080x1920", r["note"])
            self.assertTrue(r["license_url"].startswith("https://mixkit.co/license/"))
        self.assertFalse(sources.check(os.path.join(out, "sources.json"),
                                       [os.path.join(out, g["file"]) for g in res["got"]]))

    def test_same_set_only_fills_when_short_and_says_so(self):
        cards = [(100343, 1723061803), (100345, 1723061931), (9, None)]
        dims = {100343: (360, 640), 100345: (360, 640), 9: (640, 360)}
        http, dl, prb, _ = self.site(cards, {}, dims)
        res, code, out = self.run_mk(http, dl, prb)
        self.assertEqual([g["file"] for g in res["got"]], ["mixkit-100343.mp4", "mixkit-100345.mp4"])
        self.assertEqual(res["got"][1]["same_set_as"], "100343")
        self.assertIn("同一套布景", jload(os.path.join(out, "sources.json"))[1]["note"])
        self.assertIn("只拿到 2 条", res["note"])

    def test_final_file_not_portrait_is_removed(self):
        http, dl, prb, _ = self.site([(5, None)], {}, {5: (360, 640)}, final_dims={5: (1920, 1080)})
        res, code, out = self.run_mk(http, dl, prb)
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(os.path.join(out, "mixkit-5.mp4")))
        self.assertTrue(any("不合要求，已删" in x for x in res["notes"]))

    def test_keys_present_skip_mixkit_and_chinese_only_term_fails_honestly(self):
        os.environ["PEXELS_API_KEY"] = "k1"
        try:
            a = argparse.Namespace(en="coffee", zh="", n=1, out=tempfile.mkdtemp(), orientation="portrait",
                                   min_sec=5.0, providers="pexels", line="", purpose="素材库", publish_to="")
            res, code = stock.run_search(a, get=lambda u, headers=None: PEXELS,
                                         dl=lambda u, d: open(d, "wb").write(b"\0" * 20000), http=self.fail)
        finally:
            os.environ.pop("PEXELS_API_KEY", None)
        self.assertEqual((code, res["providers"]), (0, ["pexels"]))
        with self.assertRaises(stock.StockError):
            stock.mixkit_fetch("手冲咖啡", 3, "portrait", 5, tempfile.mkdtemp(), http=self.fail)


FEED = """<?xml version="1.0"?><rss><channel><title>声东击西</title><itunes:author>ETW Studio</itunes:author>
<item><title>#203 女性骑手</title><pubDate>Thu, 03 Mar 2022</pubDate><link>https://etw.fm/203</link>
<description><![CDATA[<p>社区活动在 Zoom 上直播</p>]]></description><enclosure url="https://a/203.mp3?x=1&amp;y=2" /></item>
<item><title>#150 数据安全</title><pubDate>Fri, 01 May 2020</pubDate><link>https://etw.fm/150</link>
<description>聊网络安全</description><enclosure url="https://a/150.mp3" /></item>
<item><title>#140 网络安全二</title><description>安全</description><enclosure url="https://a/140.mp3" /></item>
<item><title>#119 Zoom 安全吗</title><pubDate>Fri, 05 Jun 2020</pubDate><link>https://etw.fm/119</link>
<itunes:summary>&lt;b&gt;视频会议&lt;/b&gt;</itunes:summary><enclosure url="https://a/119.mp3" /></item>
</channel></rss>"""


class FindShowTest(unittest.TestCase):
    """节目名找某一期：整份 RSS 搜、去重、同名不同家必停（不联网）。"""

    def test_parse_feed_all_items(self):
        d = findshow.parse_feed(FEED)
        self.assertEqual((d["show"], d["author"], len(d["items"])), ("声东击西", "ETW Studio", 4))
        self.assertEqual(d["items"][0]["audio"], "https://a/203.mp3?x=1&y=2")
        self.assertIn("Zoom 上直播", d["items"][0]["desc"])
        self.assertEqual(d["items"][3]["desc"], "视频会议")

    def test_search_feed_full_partial_rarity(self):
        full, part, n, freq = findshow.search_feed("https://f", findshow.parse_feed(FEED), ["Zoom", "安全"])
        self.assertEqual((n, [f["title"] for f in full]), (1, ["#119 Zoom 安全吗"]))
        self.assertEqual(part[0]["title"], "#203 女性骑手")  # 少见的词（Zoom）对上排前面
        self.assertEqual(freq, {"Zoom": 2, "安全": 3})
        self.assertIn('--source-page "https://etw.fm/119"', full[0]["fetch"])

    def run_resolve(self, name=None, episode=None, feed=None, pages=None, yt=()):
        args = argparse.Namespace(name=name, episode=episode, feed=feed)

        def http_get(url):
            for k, v in (pages or {}).items():
                if url.startswith(k):
                    return v
            raise OSError("没有这页：" + url)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = findshow.resolve(args, http_get=http_get, ytsearch=lambda q, n: list(yt),
                                  check_url=lambda u: "x", log=lambda *a: None)
        return rc, json.loads(buf.getvalue())

    ITUNES = json.dumps({"results": [
        {"collectionName": "声东击西", "artistName": "ETW Studio", "trackCount": 4, "feedUrl": "https://f/etw"},
        {"collectionName": "声东击西小杨说", "artistName": "M", "trackCount": 6, "feedUrl": "https://f/xy"},
        {"collectionName": "声东击西小杨说", "artistName": "M", "trackCount": 6, "feedUrl": "https://f/xy"},
        {"collectionName": "声东击西小杨说", "artistName": "M", "trackCount": 6, "feedUrl": "https://f/xy"},
        {"collectionName": "别的节目", "artistName": "Z", "feedUrl": "https://f/z"}]})

    def test_feed_episode_one_vs_none(self):
        rc, out = self.run_resolve(feed="https://f/etw", episode="Zoom 安全", pages={"https://f/etw": FEED})
        self.assertEqual((rc, out["status"], out["searched"]), (0, "one", 4))
        rc, out = self.run_resolve(feed="https://f/etw", episode="Zoom 隐私", pages={"https://f/etw": FEED})
        self.assertEqual((rc, out["status"]), (findshow.ASK, "ask"))
        self.assertIn("没有一期", out["reasons"][0])
        rc, out = self.run_resolve(feed="https://f/etw", pages={"https://f/etw": FEED})
        self.assertEqual((rc, out["total"], len(out["latest"])), (0, 4, 4))

    def test_same_name_other_family_must_ask_and_dedupes(self):
        yt = [{"title": "Zoom到底安全吗？【声东击西】", "channel": "声东击西", "url": "https://y/1"},
              {"title": "Zoom到底安全吗？【声东击西】", "channel": "声东击西", "url": "https://y/1"},
              {"title": "Zoom 安全風波", "channel": "SinTak", "url": "https://y/2"}]
        pages = {"https://itunes.apple.com": self.ITUNES, "https://f/etw": FEED.replace("#119 Zoom 安全吗", "#119 视频"),
                 "https://f/xy": "<rss><channel><title>声东击西小杨说</title></channel></rss>"}
        rc, out = self.run_resolve(name="声东击西", episode="Zoom 安全", pages=pages, yt=yt)
        self.assertEqual((rc, out["status"]), (findshow.ASK, "ask"))
        self.assertTrue(any("同名不同家" in r for r in out["reasons"]))
        titles = [s["title"] for s in out["shows"]]
        self.assertEqual(titles.count("声东击西小杨说"), 1)              # 重复的去掉
        self.assertNotIn("别的节目", titles)
        self.assertEqual(len(out["full"]), 1)                          # YouTube 那条对上了，也照样要问
        self.assertEqual(out["shows"][0]["searched"], 4)               # 整份 RSS 全搜
        self.assertEqual([o["author"] for o in out["others"] if o["source"] == "YouTube"], ["SinTak"])

    def test_single_family_one_hit_ok_two_hits_ask(self):
        itunes = json.dumps({"results": [{"collectionName": "声东击西", "artistName": "ETW Studio",
                                          "feedUrl": "https://f/etw"}]})
        rc, out = self.run_resolve(name="声东击西", episode="Zoom 安全",
                                   pages={"https://itunes.apple.com": itunes, "https://f/etw": FEED})
        self.assertEqual((rc, out["status"], out["full"][0]["title"]), (0, "one", "#119 Zoom 安全吗"))
        rc, out = self.run_resolve(name="声东击西", episode="安全",
                                   pages={"https://itunes.apple.com": itunes, "https://f/etw": FEED})
        self.assertEqual((rc, out["status"]), (findshow.ASK, "ask"))
        self.assertIn("对上全部关键词的有 3 期", out["reasons"][0])

    def test_name_only_two_families_ask(self):
        rc, out = self.run_resolve(name="声东击西", pages={"https://itunes.apple.com": self.ITUNES})
        self.assertEqual((rc, out["status"], len(out["shows"])), (findshow.ASK, "ask", 2))


def urllib_unquote(u):
    import urllib.parse
    return urllib.parse.unquote(u)


class AsrSentenceTest(unittest.TestCase):
    LINES = [json.dumps(x) for x in (
        {"start": 0, "end": 240, "text": "方"}, {"start": 240, "end": 540, "text": "法"},
        {"start": 540, "end": 600, "text": "。"},
        {"start": 1000, "end": 1300, "text": "我"}, {"start": 1300, "end": 1600, "text": "们"},
        {"start": 1600, "end": 1700, "text": "讲"}, {"start": 1700, "end": 1800, "text": "。"},
        {"start": 2500, "end": 2800, "text": "第"}, {"start": 2800, "end": 3100, "text": "二"},
    )]

    def test_words_to_sentences(self):
        ss = grab.words_to_sentences(self.LINES, 100.0)
        self.assertEqual([x["t"] for x in ss], ["方法。", "我们讲。", "第二"])
        self.assertAlmostEqual(ss[1]["s"], 101.0)

    def test_window_snap_and_truncation_guard(self):
        ss = grab.words_to_sentences(self.LINES, 100.0)
        s, e, how = grab.snap_in_window(ss, 101.3, 101.5, 100.0, 103.2)
        self.assertAlmostEqual(s, 100.85, places=2)   # 「我们讲。」句首（留 0.15 秒）
        self.assertAlmostEqual(e, 101.95, places=2)   # 最后一个字结束＋0.25 秒
        s, e, how = grab.snap_in_window(ss, 100.2, 102.9, 100.0, 103.2)
        self.assertEqual((s, e), (100.2, 102.9))      # 第一句和最后一句被窗口截断，两头都不动
        self.assertIn("起点没动", how)
        self.assertIn("终点没动", how)


class CombineEndsTest(unittest.TestCase):
    """2026-12-03 评测：苹果识别几乎不给句号，原来那一头就不动、登记表却写「按识别句号扩到整句」。"""

    def test_no_asr_uses_pauses_per_end_and_says_so(self):
        from snapping import combine_ends
        s, e, how = combine_ends(10.0, 20.0, None, [(8.0, 9.2), (21.0, 21.6)])
        self.assertEqual((s, e), (9.1, 21.15))
        self.assertIn("起点按停顿", how)
        self.assertIn("终点按停顿", how)
        self.assertNotIn("识别句号", how.replace("识别没给句号", ""))

    def test_asr_end_unmoved_falls_back_to_pause_only_for_that_end(self):
        from snapping import combine_ends
        asr = (9.5, 20.0, "按本机识别的句号扩到整句；结尾那句太长、超出取样窗口，终点没动")
        s, e, how = combine_ends(10.0, 20.0, asr, [(21.0, 21.6)])
        self.assertEqual((s, e), (9.5, 21.15))
        self.assertIn("起点按识别句号", how)
        self.assertIn("终点按停顿", how)

    def test_nothing_found_says_listen(self):
        from snapping import combine_ends
        s, e, how = combine_ends(10.0, 20.0, None, [], [])
        self.assertEqual((s, e), (10.0, 20.0))
        self.assertEqual(how.count("请学员听"), 2)


class TrustedEndTest(unittest.TestCase):
    """评测 g1：识别在「就是」后面错打句号，成品停在半句。"""

    def test_dangling_end_moves_to_next_complete_sentence(self):
        from snapping import dangling, next_trusted_end, trusted_end
        sents = [{"s": 0, "e": 5, "t": "我觉得可能对我自己来讲就是。"}, {"s": 5.1, "e": 9, "t": "我更想做一个有意思的东西。"}]
        sil = [(5.0, 5.08), (9.05, 9.8)]
        self.assertTrue(dangling(sents[0]["t"]))
        self.assertFalse(dangling(sents[1]["t"]))
        self.assertFalse(trusted_end(sents, 5, sil))
        self.assertEqual(next_trusted_end(sents, 5, sil, 20), 9.15)

    def test_end_without_following_pause_not_trusted(self):
        from snapping import trusted_end
        self.assertFalse(trusted_end([{"s": 0, "e": 5, "t": "这是完整的一句。"}], 5, [(7.0, 8.0)]))
        self.assertTrue(trusted_end([{"s": 0, "e": 5, "t": "这是完整的一句。"}], 5, [(5.1, 5.8)]))


class NoKeyAskTest(unittest.TestCase):
    def test_no_key_and_no_consent_asks_instead_of_scraping(self):
        old = {k: os.environ.pop(k, None) for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "COVERR_API_KEY")}
        boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该联网"))  # noqa: E731
        try:
            a = argparse.Namespace(en="coffee", zh="咖啡", n=3, out=tempfile.mkdtemp(), orientation="portrait",
                                   min_sec=5.0, providers="pexels,pixabay,coverr", line="", purpose="素材库", publish_to="")
            res, code = stock.run_search(a, get=boom, dl=boom, http=boom, prb=boom, hsh=boom)
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
        self.assertEqual(code, 9)
        self.assertTrue(res["ask"])
        self.assertIn("Mixkit", res["message"])
        self.assertIn("manual", res)


if __name__ == "__main__":
    unittest.main(verbosity=1)
