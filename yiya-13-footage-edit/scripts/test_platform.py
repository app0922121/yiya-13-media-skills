#!/usr/bin/env python3
"""Mac / Windows 两边的系统功能层测试：人脸、认字、分词、画字（Mac 走 Apple Vision，Windows 走 winvision.ps1）、
whisper 逐字识别、路径与编码小工具。运行：python3 -I test_platform.py（Windows：python -I -X utf8 test_platform.py）

可选环境变量（没设就跳过对应测试）：
  YIYA_FACE_SAMPLE   一张有正脸的照片（CI 用 NASA 公有领域的 Neil Armstrong 标准照）
  YIYA_SPEECH_SAMPLE 一段有人说话的音频；配合 whisper-cli 和 ~/.yiya/whisper/ 里的模型（或 YIYA_WHISPER_MODEL）测逐字识别
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hlcaps  # noqa: E402
import oscompat  # noqa: E402
import reframe  # noqa: E402
import winvision  # noqa: E402

HAS_FF = bool(shutil.which("ffmpeg"))
HAS_OS = bool(shutil.which("osascript")) if sys.platform == "darwin" else bool(os.name == "nt" and winvision.powershell())
OCR_JS = hlcaps.OCR_JS


class PureTest(unittest.TestCase):
    def test_read_words_joins_split_characters(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "w.jsonl")
            zhe, ge = "这".encode(), "个".encode()
            lines = [b'{"start":0,"end":100,"text":"' + zhe[:2] + b'"}',
                     b'{"start":100,"end":200,"text":"' + zhe[2:] + ge + b'"}',
                     b'{"start":200,"end":300,"text":"\xbc\xe5\xa5\xbd"}',  # 开头是孤立的续字节：丢掉坏字节，后面的字留着
                     b'{"start":300,"end":400,"text":"\xe5\x95"}']               # 结尾半个字：丢掉
            with open(p, "wb") as f:
                f.write(b"\n".join(lines) + b"\n{\"start\":4")  # 最后一行只写了一半
            w = oscompat.read_words(p)
            self.assertEqual([x["text"] for x in w], ["这个", "好"])
            self.assertEqual((w[0]["start"], w[0]["end"]), (0, 200))
        finally:
            shutil.rmtree(d)

    def test_filter_and_list_path(self):
        if os.name == "nt":
            self.assertEqual(oscompat.filter_path(r"C:\a b\m.rnnn"), r"C\:/a b/m.rnnn")
            self.assertEqual(oscompat.list_path(r"C:\x\y.mkv"), "C:/x/y.mkv")
        else:
            self.assertEqual(oscompat.filter_path("/a/b.rnnn"), "/a/b.rnnn")

    def test_asr_model_prefers_explicit(self):
        self.assertEqual(oscompat.asr_model("/x/ggml-small.bin"), "/x/ggml-small.bin")
        self.assertEqual(oscompat.asr_args("apple"), ["--language", "zh_CN"])
        self.assertIn("--prompt", oscompat.asr_args("/x/ggml-small.bin"))

    def test_winvision_maps_every_mac_script(self):
        import assemble
        self.assertEqual(winvision.kind_of(reframe.FACES_JS), "faces")
        self.assertEqual(winvision.kind_of(reframe.TEXT_JS), "draw")
        self.assertEqual(winvision.kind_of(hlcaps.OCR_JS), "ocr")
        self.assertEqual(winvision.kind_of(hlcaps.TOK_JS), "tokens")
        self.assertEqual(winvision.kind_of(assemble.TEXT_JS), "textboxes")

    def test_ps1_no_case_clash(self):  # PowerShell 变量名不分大小写：$w 会覆盖 $W（CI 第一次跑就踩过）
        import re
        src = re.sub(r"#[^\n]*", "", open(winvision.PS1, encoding="ascii").read())
        for fn in re.split(r"\nfunction ", src):
            seen = {}
            for n in set(re.findall(r"\$([A-Za-z_]\w*)", fn)):
                seen.setdefault(n.lower(), set()).add(n)
            self.assertEqual([v for v in seen.values() if len(v) > 1], [], fn.split("{")[0][:40])

    def test_ps1_is_ascii(self):  # Windows PowerShell 5.1 按系统代码页读无 BOM 的脚本，非 ASCII 会读坏
        with open(winvision.PS1, "rb") as f:
            self.assertTrue(f.read().isascii())


@unittest.skipUnless(HAS_OS and HAS_FF, "需要 Mac 的 osascript 或 Windows 的 PowerShell，以及 ffmpeg")
class SystemVisionTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="平台测试 ")  # 带中文和空格的路径

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_draw_then_read_back(self):
        """画一行中文 → 系统认字读回来（同时测了画字、认字、中文路径）。"""
        png = os.path.join(self.d, "字.png")
        font = reframe.draw_texts([{"text": "今天聊剪辑节奏", "out": png, "size": 72, "color": [1, 1, 1], "stroke": 8, "box": 0.8}],
                                  900, 160)
        self.assertTrue(font)
        jpg = os.path.join(self.d, "字.jpg")  # 认字用不透明的图：铺黑底
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=900x160", "-i", png,
                        "-filter_complex", "overlay", "-frames:v", "1", jpg], check=True)
        out, err = reframe.osa(OCR_JS, [jpg])
        self.assertIsNone(err, err)
        lines = json.loads(out)[0]
        text = "".join(x[0] for x in lines)
        self.assertGreaterEqual(sum(c in text for c in "今天聊剪辑节奏"), 5, text)
        x, y, w, h = lines[0][2:6]
        self.assertTrue(0 <= x < 0.5 and 0.1 < y < 0.7 and w > 0.2 and h > 0.1, lines[0])  # 左上原点、归一化

    def test_tokens(self):
        toks = hlcaps.tokens(["今天我们来聊一下剪辑", ""])
        self.assertEqual(len(toks), 2)
        self.assertGreaterEqual(len(toks[0]), 3)
        self.assertEqual(sum(n for _, n in toks[0]), len("今天我们来聊一下剪辑"))

    def test_no_face_on_plain_frame(self):
        p = os.path.join(self.d, "灰.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=gray:s=640x360", "-frames:v", "1", p], check=True)
        faces, err = reframe.detect_faces([p])
        self.assertIsNone(err, err)
        self.assertEqual(faces, [[]])

    @unittest.skipUnless(os.environ.get("YIYA_FACE_SAMPLE"), "没设 YIYA_FACE_SAMPLE")
    def test_face_found_on_portrait(self):
        p = os.path.join(self.d, "脸.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", os.environ["YIYA_FACE_SAMPLE"], "-vf", "scale=640:-2", p], check=True)
        faces, err = reframe.detect_faces([p, None])
        self.assertIsNone(err, err)
        self.assertIsNone(faces[1])
        self.assertGreaterEqual(len(faces[0]), 1)
        x, y, w, h = faces[0][0]
        self.assertTrue(0.2 < x + w / 2 < 0.8 and 0 < y < 0.6 and 0.08 < w < 0.8, faces[0])


@unittest.skipUnless(HAS_FF and os.environ.get("YIYA_SPEECH_SAMPLE") and oscompat.whisper_cli()
                     and oscompat.asr_model("apple") not in (None, "apple"), "要 whisper-cli、whisper 模型和 YIYA_SPEECH_SAMPLE")
class WhisperTest(unittest.TestCase):
    def test_word_level_timestamps(self):
        d = tempfile.mkdtemp(prefix="识别 ")
        try:
            raw = os.path.join(d, "w.jsonl")
            r = oscompat.whisper_words(os.environ["YIYA_SPEECH_SAMPLE"], raw, oscompat.asr_model("apple"))
            self.assertEqual(r.returncode, 0, r.stderr)
            w = oscompat.read_words(raw)
            self.assertGreater(len(w), 5)
            self.assertTrue(all(x["end"] >= x["start"] for x in w))
            self.assertLess(max(len(x["text"].strip()) for x in w), 12)  # 逐字／逐词，不是整句一行
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    oscompat.ensure_utf8(__file__)
    unittest.main(verbosity=2)
