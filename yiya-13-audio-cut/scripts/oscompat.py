#!/usr/bin/env python3
# 自动复制自 yiya-13-auto-cut/scripts/oscompat.py（正本），勿手改；改正本后跑 python3 -I tools/sync_shared.py
"""Mac / Windows 两边都能跑的几件小事（只用标准库）。各脚本开头调 ensure_utf8，识别前调 asr_model / asr_args。

- Windows 的 Python 默认按 GBK 读写文件和命令输出，中文会乱码或报错：没开 UTF-8 模式就带 `-X utf8` 把自己重跑一遍。
- 语音识别：Mac（macOS 26+）用 auto-editor 自带的苹果识别（model="apple"）；Windows 没有苹果识别，换成 whisper 模型文件，
  放在 ~/.yiya/whisper/ 下（Windows 即 %USERPROFILE%\\.yiya\\whisper\\），或用环境变量 YIYA_WHISPER_MODEL 指定路径。
  设了 YIYA_WHISPER_MODEL 时 Mac 上也改用 whisper（老系统没有苹果识别时用，也方便在 Mac 上测 Windows 的识别路线）。
- ffmpeg 滤镜参数里的文件路径：Windows 的 `C:\\` 里冒号和反斜杠会被滤镜语法吃掉，换成 `C\\:/` 写法。
"""
import glob
import os
import shutil
import subprocess
import sys

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
WHISPER_DIR = os.path.join(os.path.expanduser("~"), ".yiya", "whisper")
# whisper 对中文常出繁体、不带标点、把「嗯」「呃」吞掉；提示词里带简体、标点和语气词，能明显改善（三项本机实测见 CHANGELOG）
WHISPER_PROMPT = "嗯，呃，那个，就是说。以下是普通话的句子，用简体中文，带标点。"
NO_MODEL = ("这台电脑没有苹果语音识别（要 macOS 26 以上），也没找到 whisper 模型文件或 whisper-cli",
            "没有逐字时间，没法判断剪哪里",
            "照 README「Windows 安装」下载 whisper.cpp（whisper-cli）和一个模型（推荐 ggml-large-v3-turbo-q5_0.bin，约 550MB），"
            "都放进 " + WHISPER_DIR + "；或设环境变量 YIYA_WHISPER_MODEL=模型路径")


def ensure_utf8(script):
    """Windows 上没开 UTF-8 模式就用 `python -X utf8` 重跑自己（保留 -I），退出码原样带回。Mac 上什么都不做。"""
    if IS_WIN and not sys.flags.utf8_mode:
        flags = ["-I"] if sys.flags.isolated else []
        sys.exit(subprocess.call([sys.executable] + flags + ["-X", "utf8", os.path.abspath(script)] + sys.argv[1:]))


def whisper_models():
    """~/.yiya/whisper/ 下的模型文件，大的在前（大模型认得准）。"""
    found = glob.glob(os.path.join(WHISPER_DIR, "*.bin")) + glob.glob(os.path.join(WHISPER_DIR, "*.gguf"))
    return sorted(found, key=os.path.getsize, reverse=True)


def asr_model(model="apple"):
    """把「apple」换成这台电脑真能用的识别模型：设了 YIYA_WHISPER_MODEL 就用它；Mac 用 apple；别的系统找 ~/.yiya/whisper/。
    传进来的不是 apple（用户 --model 指定了模型路径）就原样用。找不到返回 None。"""
    if model and model != "apple":
        return model
    env = os.environ.get("YIYA_WHISPER_MODEL")
    if env:
        return env
    if IS_MAC:
        return "apple"
    found = whisper_models()
    return found[0] if found else None


def asr_args(model):
    """auto-editor whisper 的语言参数：苹果用 zh_CN；whisper 用 zh＋提示词；parakeet 模型自己判语言、不收提示词。"""
    if model == "apple":
        return ["--language", "zh_CN"]
    if "parakeet" in os.path.basename(model).lower():
        return []
    return ["--language", "zh", "--prompt", WHISPER_PROMPT]


def filter_path(p):
    """放进 ffmpeg 滤镜参数（单引号里）的文件路径。Windows：C:\\a\\b → C\\:/a/b；Mac 原样。"""
    if IS_WIN:
        p = p.replace("\\", "/").replace(":", "\\:")
    return p


def list_path(p):
    """写进 ffmpeg concat 清单（file '…'）的路径：Windows 统一用正斜杠。"""
    return p.replace("\\", "/") if IS_WIN else p



def _fix_bytes(items):
    """[(bytes, 词条dict)] → 把被拆开的半个汉字接回去。只有「结尾缺字节」才往后接；中间坏掉的字节直接丢，不连累后面的词。"""
    out, pend = [], None
    for b, w in items:
        if pend:
            b, w["start"] = pend[0] + b, pend[1]["start"]
            pend = None
        try:
            w["text"] = b.decode("utf-8")
        except UnicodeDecodeError as e:
            if e.reason == "unexpected end of data" and len(b) - e.start < 4:
                pend = (b, w)
                continue
            w["text"] = b.decode("utf-8", "ignore")
        if w["text"]:
            out.append(w)
    if pend:
        pend[1]["text"] = pend[0].decode("utf-8", "ignore")
        if pend[1]["text"]:
            out.append(pend[1])
    return out


def read_words(raw):
    """读逐词 JSON 行（auto-editor whisper --split-words 或 whisper_words 写的，毫秒），返回 [{text, start, end}]。
    whisper 模型按字节切词，一个汉字常被拆在相邻两行（各带半个字的字节，直接按 UTF-8 读会报错）：把拆开的字节接回去，
    时间取第一段的开头到最后一段的结尾。苹果识别不会拆字，原样返回。"""
    import json
    items = []
    with open(raw, "rb") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                w = json.loads(line.decode("utf-8", "surrogateescape"))
            except ValueError:  # 识别中途崩溃时最后一行可能只写了一半
                continue
            items.append((str(w.get("text", "")).encode("utf-8", "surrogateescape"), w))
    return _fix_bytes(items)


def whisper_cli():
    """whisper.cpp 的命令行（whisper-cli）：PATH 里的，或解压在 ~/.yiya/whisper/ 下的。没有返回 None。"""
    p = shutil.which("whisper-cli")
    if p:
        return p
    names = ("whisper-cli.exe", "whisper-cli")
    for d, _, files in os.walk(WHISPER_DIR):
        for n in names:
            if n in files:
                return os.path.join(d, n)
    return None


def short_path(p):
    """Windows：路径里有中文（比如用户名是中文）时换成 8.3 短路径，whisper-cli 这类命令行程序才打得开。Mac 原样。"""
    if not IS_WIN or p.isascii():
        return p
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(p, buf, 1024)
        return buf.value if 0 < n < 1024 and buf.value.isascii() else p
    except Exception:  # noqa: BLE001
        return p


def whisper_words(src, raw, model, timeout=None):
    """用 whisper.cpp 逐字识别 src，写成和 auto-editor whisper --split-words 一样的逐行 JSON（毫秒）到 raw。
    auto-editor 自带的 whisper 只在空格处分词，中文整句才一行，没法按字剪；whisper-cli 的 -ml 1 能逐字给时间。
    返回 subprocess.CompletedProcess（returncode 非 0 表示失败，stderr 里是原因）。"""
    import json
    import tempfile
    cli = whisper_cli()
    if not cli:
        return subprocess.CompletedProcess([], 127, "", "找不到 whisper-cli")
    d = tempfile.mkdtemp(prefix="wsp-")
    try:  # 在临时文件夹里用相对路径跑：路径里有中文时 Windows 上的命令行程序常打不开
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "16000",
                            "-c:a", "pcm_s16le", os.path.join(d, "a.wav")], capture_output=True)
        if r.returncode:
            return subprocess.CompletedProcess([], r.returncode, "", r.stderr.decode("utf-8", "replace")[-300:])
        cmd = [cli, "-m", short_path(os.path.abspath(model)), "-f", "a.wav", "-l", "zh", "--prompt", WHISPER_PROMPT,
               "-ml", "1", "-oj", "-of", "out", "-np", "-t", str(max(1, min(8, os.cpu_count() or 4)))]
        try:
            r = subprocess.run(cmd, cwd=d, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(cmd, 124, "", "whisper-cli 超时")
        out = os.path.join(d, "out.json")
        if r.returncode or not os.path.exists(out):
            return subprocess.CompletedProcess(cmd, r.returncode or 1, "", r.stderr.decode("utf-8", "replace")[-300:])
        with open(out, "rb") as f:
            data = json.loads(f.read().decode("utf-8", "surrogateescape"))
        with open(raw, "wb") as f:
            for seg in data.get("transcription", []):
                t = seg.get("text", "")
                if not t.strip() or t.strip().startswith("["):  # [BLANK_AUDIO] 这类不是说的话
                    continue
                o = seg.get("offsets", {})
                line = json.dumps({"start": o.get("from", 0), "end": o.get("to", 0), "text": t}, ensure_ascii=False)
                f.write(line.encode("utf-8", "surrogateescape") + b"\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    finally:
        shutil.rmtree(d, ignore_errors=True)
