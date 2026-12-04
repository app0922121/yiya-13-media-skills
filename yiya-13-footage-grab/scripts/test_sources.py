#!/usr/bin/env python3
"""footage-grab 测试之二（不联网、不需要 ffmpeg）：登记表、风险规则表、学员回答后改档、交付必说的话、
句尾可信判断、没 key 时的大白话和 key 不落盘。test_grab.py 会把这里的测试一起跑。
运行：python3 -I test_sources.py（只跑这部分）或 python3 -I test_grab.py（全部）"""
import argparse
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import grab  # noqa: E402
import sources  # noqa: E402
import stock  # noqa: E402
from snapping import continues, next_trusted_end, trusted_end  # noqa: E402


def _jload(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def base_rec(**kw):
    r = {"file": "a.mp4", "kind": "视频", "platform": "YouTube", "source_url": "https://www.youtube.com/watch?v=x",
         "author": "某频道", "license": "未授权（平台标准许可）", "clip_start": 10, "clip_end": 40,
         "purpose": "引用评论", "restriction": "引用须注明出处", "grabbed_at": "2026-12-03", "commercial": "待核",
         "attribution": "某频道《某作品》https://www.youtube.com/watch?v=x"}
    r.update(kw)
    return r


LIB = dict(platform="Pexels", license="Pexels License", license_checked="2026-12-03", commercial="可", purpose="素材库")


class SourcesTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.reg = os.path.join(self.d, "sources.json")

    def test_fields_cover_required(self):
        for k in ("source_url", "author", "license", "grabbed_at", "clip_start", "clip_end", "restriction", "risk",
                  "quote_ok"):
            self.assertIn(k, sources.FIELDS)

    def test_add_fills_date_id_sha_and_risk(self):
        with open(os.path.join(self.d, "a.mp4"), "wb") as f:
            f.write(b"x" * 100)
        r = sources.add(self.reg, base_rec(grabbed_at="", risk="绿", quote_ok="是"))
        self.assertEqual(r["id"], "S001")
        self.assertRegex(r["grabbed_at"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(len(r["sha256"]), 64)
        self.assertEqual(r["risk"], "黄")  # 手填的「绿」不算数，按规则算
        r2 = sources.add(self.reg, base_rec(file="b.mp4"))
        self.assertEqual(r2["id"], "S002")
        self.assertEqual(len(_jload(self.reg)), 2)

    def test_add_rejects_missing_and_bad_values(self):
        for bad in (base_rec(author=""), base_rec(source_url=""), base_rec(clip_end=""), base_rec(kind="电影"),
                    base_rec(purpose="随便"), base_rec(flags="奇怪标记"), base_rec(clip_start=50, clip_end=40),
                    base_rec(source_url="youtube上看到的"), base_rec(quote_ok="差不多")):
            with self.assertRaises(ValueError):
                sources.add(self.reg, bad)
        self.assertFalse(os.path.exists(self.reg))  # 不合格不留半条

    def test_check(self):
        sources.add(self.reg, base_rec(file="a.mp4"))
        rows = _jload(self.reg)
        rows.append({"file": "c.mp4", "author": ""})  # 手改出来的半条
        with open(self.reg, "w", encoding="utf-8") as f:
            json.dump(rows, f)
        res = sources.check(self.reg, [os.path.join(self.d, "a.mp4"), os.path.join(self.d, "b.mp4"),
                                       os.path.join(self.d, "c.mp4")])
        self.assertEqual([x["file"].rsplit("/", 1)[-1] for x in res], ["b.mp4", "c.mp4"])
        self.assertEqual(res[0]["missing"], ["未登记"])
        self.assertIn("author", res[1]["missing"])

    def test_credits(self):
        sources.add(self.reg, base_rec(attribution="Video by A on Pexels（https://pexels.com/v/1）"))
        sources.add(self.reg, base_rec(file="own.mp4", purpose="自有", attribution=""))
        self.assertEqual(sources.credits(self.reg).count("\n"), 0)


class RiskTableTest(unittest.TestCase):
    """规则表逐条命中（每条至少一例），外加懂行审 E-P0-3 的原样复现。"""
    CASES = [  # (记录, 档, 命中的规则)
        (base_rec(author=""), "红", "R1"),
        (base_rec(flags=["付费内容"]), "红", "R2"),
        (base_rec(flags=["影视综艺"]), "红", "R2"),
        (base_rec(purpose="整段搬运"), "红", "R3"),
        (base_rec(purpose="仅个人学习"), "红", "R3"),
        (base_rec(kind="音乐", flags=["仅限抖音"], publish_to="抖音,B站"), "红", "R4"),
        (base_rec(commercial="不可"), "红", "R5"),
        (base_rec(purpose="已获授权"), "红", "R6"),                       # 说有授权但没凭证
        (base_rec(purpose="教学"), "红", "R7"),                           # 发平台不属于第24条第（六）项
        (base_rec(purpose="教学", publish_to=""), "红", "R7"),            # 没写发哪也按要发布算
        (base_rec(purpose="待定"), "红", "R7"),
        (base_rec(purpose="素材库"), "红", "R7"),                         # 别人的视频不能当素材库用
        (base_rec(), "红", "R8"),                                         # 引用评论但没确认三件事
        (base_rec(quote_ok="是", attribution=""), "红", "R8"),            # 确认了却没写出处
        (base_rec(purpose="自有", platform="自有", source_url="自有"), "绿", "G1"),
        (base_rec(purpose="已获授权", note="作者微信授权截图 2026-12-01"), "绿", "G2"),
        (base_rec(**LIB), "绿", "G3"),
        (base_rec(quote_ok="是"), "黄", "Y1"),
        (base_rec(quote_ok="是", flags=["有可识别的人或商标"]), "黄", "Y1"),
        (base_rec(kind="音乐", flags=["仅限抖音"], publish_to="抖音", quote_ok="是"), "黄", "Y1"),
        (base_rec(**dict(LIB, license_checked="")), "黄", "Y9"),
        (base_rec(**dict(LIB, commercial="待核")), "黄", "Y9"),
        (base_rec(**dict(LIB, kind="音乐")), "黄", "Y9"),                 # 素材库音乐会被 Content ID 认领
        (base_rec(**dict(LIB, flags=["AI生成"])), "黄", "Y9"),
        (base_rec(**dict(LIB, flags=["有可识别的人或商标"])), "黄", "Y9"),
        (base_rec(**dict(LIB, used_login=True)), "黄", "Y9"),
    ]

    def test_each_case_hits_expected_rule(self):
        for rec, tier, rid in self.CASES:
            d = sources.risk_detail(rec)
            self.assertEqual((d["risk"], d["rule"]), (tier, rid), rec)
            self.assertEqual(sources.risk(rec), tier)

    def test_every_rule_is_covered(self):
        hit = {sources.risk_detail(rec)["rule"] for rec, _, _ in self.CASES}
        self.assertEqual(hit, {r[0] for r in sources.RULES})

    def test_review_e_p0_3_unlicensed_teaching_with_person_is_red(self):
        rec = base_rec(license="未授权（平台标准许可）", purpose="教学", flags=["有可识别的人或商标"], publish_to="抖音")
        d = sources.risk_detail(rec)
        self.assertEqual(d["risk"], "红")
        self.assertIn("授权", d["ask"])
        self.assertIn("出处", d["ask"])
        self.assertTrue(any("第1019条" in x for x in d["reminders"]))

    def test_portrait_reminder(self):
        self.assertTrue(any("肖像权" in x for x in sources.risk_detail(base_rec(quote_ok="是"))["reminders"]))
        self.assertFalse(sources.risk_detail(base_rec(**LIB))["reminders"])           # 素材库没标人就不提醒
        self.assertFalse(sources.risk_detail(base_rec(kind="音频", quote_ok="是"))["reminders"])

    def test_red_asks_are_plain_words(self):
        for _, _, _, _, ask in sources.RULES:
            for w in ("json", "purpose", "quote_ok", "--", "退出码"):
                self.assertNotIn(w, ask or "")


class UpdateTest(unittest.TestCase):
    def test_answer_then_recompute_and_keep_trail(self):
        reg = os.path.join(tempfile.mkdtemp(), "sources.json")
        sources.add(reg, base_rec(purpose="教学"))
        self.assertEqual(_jload(reg)[0]["risk"], "红")
        r = sources.update(reg, "S001", {"purpose": "引用评论", "quote_ok": "是"})
        self.assertEqual(r["risk"], "黄")
        self.assertIn("学员答后改", r["note"])
        self.assertEqual(_jload(reg)[0]["risk"], "黄")
        with self.assertRaises(ValueError):
            sources.update(reg, "S001", {"risk": "绿"})   # 风险档不接受手填
        with self.assertRaises(ValueError):
            sources.update(reg, "S009", {"note": "x"})
        self.assertEqual(sources.main(["set", reg, "S001", "quote_ok=随便"]), 2)


class TellStudentTest(unittest.TestCase):
    """懂行审 G-P1-1、G-P1-2：退回低清、按停顿切的头尾，要在交付话里明说，不能只写在 note。"""

    def test_low_res_and_pause_end_and_red(self):
        recs = [dict(base_rec(), id="S001", risk="红")]
        out = grab.tell_student("起点按识别句号；终点按停顿（识别没给句号）", [("x.mp4", "视频")], recs,
                                height=lambda p: 480)
        txt = "\n".join(out)
        self.assertIn("480p", txt)
        self.assertIn("会糊", txt)
        self.assertIn("结尾", txt)
        self.assertNotIn("开头没找到", txt)
        self.assertIn("S001 是红档", txt)

    def test_clean_case_says_nothing(self):
        recs = [dict(base_rec(quote_ok="是"), id="S001", risk="黄")]
        self.assertEqual(grab.tell_student("起点按识别句号；终点按识别句号", [("x.m4a", "音频")], recs,
                                           height=lambda p: 1/0), [])


class SentenceEndTest(unittest.TestCase):
    """g2：「…对吧笔记本一个控制器以及几根连接线等等。」苹果识别的字结束时间伸进停顿里；承接词开头的下一句说明话没完。"""

    def test_word_end_inside_pause_is_trusted(self):
        s = [{"s": 322.0, "e": 339.13, "t": "…几根不同接口的这个连接线等等。"}, {"s": 339.13, "e": 342.0, "t": "直到现在很多的大公司还保留这种传统。"}]
        self.assertTrue(trusted_end(s, 339.13, [(338.79, 339.28)]))          # 停顿比字结束早 0.34 秒开始
        self.assertFalse(trusted_end(s, 339.13, [(336.0, 336.5)]))           # 停顿整个在句尾之前，不算

    def test_next_sentence_starting_with_continuer_is_not_an_end(self):
        s = [{"s": 0, "e": 5, "t": "标配的就是麦克风、大屏幕、笔记本。"}, {"s": 5.4, "e": 9, "t": "以及几根不同接口的连接线。"},
             {"s": 9.6, "e": 12, "t": "很多大公司还保留这种传统。"}]
        sil = [(5.0, 5.4), (9.0, 9.6), (12.0, 12.8)]
        self.assertTrue(continues(s[1]["t"]))
        self.assertFalse(trusted_end(s, 5, sil))
        self.assertEqual(next_trusted_end(s, 5, sil, 20), 9.15)

    def test_truncated_last_piece_is_never_an_end(self):
        s = [{"s": 0, "e": 5, "t": "这句说完了然后"}, {"s": 5.5, "e": 8, "t": "一个控制器以及几根"}]
        self.assertIsNone(next_trusted_end(s, 5, [(8.0, 9.0)], 20))


class NoKeyTalkTest(unittest.TestCase):
    """新手画像 P0：三选一不能有命令、参数、英文术语；学员贴来的 key 只在当次命令里用，不落盘。"""

    def test_message_is_plain(self):
        m = stock.NO_KEY_MESSAGE
        for w in ("--providers", "API key", "重跑", "你自己决定", "export", "环境变量", "终端"):
            self.assertNotIn(w, m)
        for w in ("①", "②", "③", "Pixabay", "Mixkit", "钥匙", "批量下载"):
            self.assertIn(w, m)
        self.assertNotIn("export", stock.manual_steps("coffee", "咖啡"))

    def test_key_never_written_to_disk(self):
        key = "SECRETKEY-0123456789"
        hits = {"hits": [{"id": i, "pageURL": f"https://pixabay.com/videos/id-{i}/", "tags": "coffee", "duration": 8,
                          "user": "u", "user_id": 1,
                          "videos": {"medium": {"url": f"https://p/{i}.mp4", "width": 1080, "height": 1920}}}
                         for i in range(1, 5)]}

        def dl(url, dst):
            with open(dst, "wb") as f:
                f.write(b"\0" * 20000)

        old = {k: os.environ.pop(k, None) for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "COVERR_API_KEY")}
        os.environ["PIXABAY_API_KEY"] = key
        out = tempfile.mkdtemp()
        try:
            a = argparse.Namespace(en="coffee", zh="咖啡", n=3, out=out, orientation="portrait", min_sec=5.0,
                                   providers="pexels,pixabay,coverr", line="", purpose="素材库", publish_to="")
            res, code = stock.run_search(a, get=lambda u, headers=None: hits, dl=dl)
        finally:
            os.environ.pop("PIXABAY_API_KEY", None)
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
        self.assertEqual(code, 0)
        self.assertNotIn(key, json.dumps(res, ensure_ascii=False))
        for root, _, files in os.walk(out):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    self.assertNotIn(key.encode(), fh.read(), f)


if __name__ == "__main__":
    unittest.main(verbosity=1)
