#!/usr/bin/env python3
"""Windows 上替代 macOS osascript（Apple Vision 等）的那一层。只用 Python 标准库＋Windows 自带的 PowerShell 5.1。

reframe.osa(js, args) 在 Windows 上转到这里：按 JXA 脚本里用到的苹果接口认出是哪件事，交给 winvision.ps1 用 Windows 自带的
同类功能做，输出格式和 Mac 版逐字段一致，上层代码不用改：
  人脸     VNDetectFaceRectanglesRequest  → Windows.Media.FaceAnalysis.FaceDetector（没有置信度，一律记 1）
  认字     VNRecognizeTextRequest          → Windows.Media.Ocr.OcrEngine（要装「中文（简体）」语言的文字识别组件）
  分词     NLTokenizer                     → Windows.Data.Text.WordsSegmenter
  画字     NSBitmapImageRep＋NSFont         → System.Drawing（微软雅黑）
两边的识别器不是同一个，人脸框大小、认字准确率会有差别；阈值是在 Mac 上标定的（见 CHANGELOG「Windows 版」）。
"""
import json
import os
import shutil
import subprocess
import tempfile

PS1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "winvision.ps1")
NO_ZH_OCR = ("这台 Windows 没装中文文字识别组件：设置 → 时间和语言 → 语言和区域 → 添加「中文(简体)」语言（勾上基本键入/光学字符识别），"
             "或管理员 PowerShell 运行 Add-WindowsCapability -Online -Name \"Language.OCR~~~zh-CN~0.0.1.0\"")


def kind_of(js):
    """按 JXA 脚本里调用的苹果接口认出要做哪件事。"""
    if "VNDetectFaceRectanglesRequest" in js:
        return "faces"
    if "VNRecognizeTextRequest" in js:
        return "ocr" if "topCandidates" in js else "textboxes"
    if "NLTokenizer" in js:
        return "tokens"
    if "NSBitmapImageRep" in js:
        return "draw"
    return None


def powershell():
    return shutil.which("powershell.exe") or shutil.which("powershell")


def run(js, args, timeout=600):
    """和 reframe.osa 一样返回 (输出文本, 错误)；不抛异常。"""
    kind = kind_of(js)
    if not kind:
        return None, "Windows 版没有对应的做法（这段脚本只在 Mac 上有）"
    ps = powershell()
    if not ps:
        return None, "本机找不到 Windows PowerShell（powershell.exe）"
    d = tempfile.mkdtemp(prefix="winv-")
    try:
        inp, out = os.path.join(d, "in.json"), os.path.join(d, "out.txt")
        with open(inp, "w", encoding="utf-8") as f:
            json.dump({"args": [os.path.abspath(a) for a in args]}, f, ensure_ascii=False)
        try:
            r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", PS1, kind, inp, out],
                               capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, f"Windows 识别超时（{timeout} 秒）"
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if r.returncode == 3 and "NO_ZH_OCR" in err:
            return None, NO_ZH_OCR
        if r.returncode or not os.path.exists(out):
            return None, (err or (r.stdout or b"").decode("utf-8", "replace")).strip()[-200:] or f"PowerShell 退出码 {r.returncode}"
        with open(out, encoding="utf-8") as f:
            return f.read().strip(), None
    finally:
        shutil.rmtree(d, ignore_errors=True)
