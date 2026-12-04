# 剪辑三件套：中文音频剪辑、抓素材、素材剪辑

面向中文自媒体新手，Mac 和 Windows 都能用，素材都在你自己电脑上处理，不上传：

| skill | 一句话 | 你可以这样跟 AI 说 | 详细用法 |
|---|---|---|---|
| **yiya-13-audio-cut** 音频剪辑 | 播客、录音、口播的声音：降噪、去「嗯呃」和重说、压停顿、统一音量、配背景音乐 | 「帮我把这期播客剪一下」「声音有杂音帮我降噪」「给我的口播配个背景音乐」 | [用法](yiya-13-audio-cut/README.md) |
| **yiya-13-footage-grab** 抓素材 | 只抓视频或播客里需要的那一段（首尾落在整句），找免费竖屏空镜，每条素材自动登记来源和版权风险 | 「把这条 B 站视频 1 分到 1 分半给我」「给『咖啡』找 3 条竖屏空镜」 | [用法](yiya-13-footage-grab/README.md) |
| **yiya-13-footage-edit** 素材剪辑 | A：长访谈切成几条竖屏高光短视频；B：给一段口播逐句配画面，拼成一条成片 | 「这期访谈切几条短视频」「给这段口播配素材」 | [用法](yiya-13-footage-edit/README.md) |

本仓库是课程《一万种人生·自媒体篇》第 13 课的配套工具。文中的 `L数字` 是课程讲稿的行号；讲稿原文不在本仓库里，涉及的地方都改写成了自己的话。

---

## 一、准备电脑（三个 skill 共用）

两种电脑都只用 Python 标准库，不用 pip 装任何东西。另外都要一个支持 SKILL.md 的 AI 工具（Claude Code、Codex、WorkBuddy 等，见「二、安装」）。

### Mac

| 需要 | 怎么查 | 怎么装 |
|---|---|---|
| macOS 26 或更新 | `sw_vers -productVersion` | 系统设置 → 软件更新（用苹果自带的中文语音识别和人脸/文字识别） |
| ffmpeg、auto-editor | `command -v ffmpeg auto-editor` | `brew install ffmpeg auto-editor` |
| yt-dlp（只有抓素材要） | `command -v yt-dlp` | `brew install yt-dlp` |
| Python 3.10+ | `python3 --version` | macOS 自带或 `brew install python` |

> 注意：`brew install` 可能顺带升级电脑里其他软件也在用的组件（比如 ffmpeg）。介意的话先 `brew deps --tree auto-editor` 看一眼。

### Windows 10 / 11

Windows 没有苹果的识别功能，换成：语音识别用开源的 whisper.cpp（要下载一个模型文件）；人脸、认字、分词、画字幕用 Windows 自带的功能（不用装）。下面的命令都在 **PowerShell** 里运行（开始菜单搜 PowerShell）。

| 需要 | 怎么查 | 怎么装 |
|---|---|---|
| Python 3.10+ | `python --version` | `winget install Python.Python.3.12`，或从 python.org 下载（安装时勾上 Add to PATH） |
| ffmpeg | `ffmpeg -version` | `winget install Gyan.FFmpeg` |
| auto-editor | `auto-editor --version` | 见下面第 1 步 |
| whisper.cpp＋模型（语音识别） | — | 见下面第 2 步 |
| yt-dlp（只有抓素材要） | `yt-dlp --version` | `winget install yt-dlp.yt-dlp` |
| 中文文字识别组件（只有切高光认原片字幕要） | — | 设置 → 时间和语言 → 语言和区域 → 添加「中文(简体)」（中文版 Windows 一般已经有） |

> `winget install` 装完要**关掉 PowerShell 再重新打开**，新装的命令才找得到。

**第 1 步：auto-editor**（一个 exe，放进专用文件夹再加进 PATH）
```powershell
$bin = "$env:USERPROFILE\.yiya\bin"; New-Item -ItemType Directory -Force $bin | Out-Null
Invoke-WebRequest https://github.com/WyattBlue/auto-editor/releases/download/31.11.0/auto-editor-windows-x86_64.exe -OutFile "$bin\auto-editor.exe"
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";$bin", "User")
```
最后一行只改你这个用户的 PATH（加一个文件夹），不动系统设置；关掉 PowerShell 重开后 `auto-editor --version` 能出版本号就好了。

**第 2 步：语音识别 whisper.cpp＋模型**（约 560MB，放在 `%USERPROFILE%\.yiya\whisper\`，脚本会自己找到）
```powershell
$w = "$env:USERPROFILE\.yiya\whisper"; New-Item -ItemType Directory -Force $w | Out-Null
Invoke-WebRequest https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip -OutFile "$w\whisper-bin-x64.zip"
Expand-Archive "$w\whisper-bin-x64.zip" -DestinationPath "$w\whisper.cpp" -Force
Invoke-WebRequest https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin -OutFile "$w\ggml-large-v3-turbo-q5_0.bin"
```
- 电脑比较旧、识别太慢的，可以换小一点的模型 `ggml-small.bin`（约 470MB，同一个下载地址把文件名换掉），认得会差一些。文件夹里有多个模型时用最大的那个。
- 模型想放别处：设环境变量 `YIYA_WHISPER_MODEL` 指向模型文件。
- 下载慢或打不开 huggingface.co 时，可以用国内镜像 hf-mirror.com（把地址里的 `huggingface.co` 换掉）。

## 二、安装

这三个 skill 用的是公开的 Agent Skills 格式（一个文件夹＋一个 `SKILL.md`），支持这种格式、并能在你电脑（Mac 或 Windows）上执行命令的 AI 工具都可以装。**三个可以一起装，也可以只装其中一个或两个**——每个文件夹都带齐了自己要用的脚本。

### 先确定装到哪个文件夹
| 你用的工具 | skill 文件夹 | 实测情况 |
|---|---|---|
| Claude Code | `~/.claude/skills/` | ✅ 开发和评测都在这里做的 |
| Codex（OpenAI 命令行、编辑器插件） | `~/.agents/skills/`（[官方文档](https://learn.chatgpt.com/docs/build-skills)） | ⚪ 没实测 |
| WorkBuddy（腾讯） | `~/.workbuddy/skills/`（来自社区教程，未找到官方文档） | ⚪ 没实测；它的任务在沙箱里跑，可能拦住本机命令和系统的识别功能 |
| ChatGPT 桌面版 | 官方说支持单独的 skill，但没写怎么添加本地文件夹；建议在同一台电脑上用 Codex | ⚪ 没实测 |
| ChatGPT 网页版 / 手机版 | — | ❌ 用不了：要在你电脑本机运行 ffmpeg 和识别 |

Windows 上这些文件夹在 `%USERPROFILE%` 下面（比如 `C:\Users\你的名字\.claude\skills\`）。

下面的命令都用 `SKILLS_DIR` 代表这个文件夹，先按你的工具设一下（只选一行）：
```bash
SKILLS_DIR=~/.claude/skills      # Claude Code
SKILLS_DIR=~/.agents/skills      # Codex
SKILLS_DIR=~/.workbuddy/skills   # WorkBuddy
```
Windows（PowerShell）：
```powershell
$SKILLS_DIR = "$env:USERPROFILE\.claude\skills"      # Claude Code；Codex 换成 .agents\skills，WorkBuddy 换成 .workbuddy\skills
```

### 方式 1：全部装
```bash
git clone --depth 1 https://github.com/app0922121/yiya-13-media-skills.git /tmp/yiya-media
mkdir -p "$SKILLS_DIR"
cp -R /tmp/yiya-media/yiya-13-* "$SKILLS_DIR"/
```

### 方式 2：只装一个（以音频剪辑为例）
```bash
git clone --depth 1 https://github.com/app0922121/yiya-13-media-skills.git /tmp/yiya-media
mkdir -p "$SKILLS_DIR"
cp -R /tmp/yiya-media/yiya-13-audio-cut "$SKILLS_DIR"/
```
把最后一行的 `yiya-13-audio-cut` 换成 `yiya-13-footage-grab` 或 `yiya-13-footage-edit` 就是装另外两个。

### Windows（PowerShell）
```powershell
git clone --depth 1 https://github.com/app0922121/yiya-13-media-skills.git "$env:TEMP\yiya-media"
New-Item -ItemType Directory -Force $SKILLS_DIR | Out-Null
Copy-Item -Recurse -Force "$env:TEMP\yiya-media\yiya-13-*" $SKILLS_DIR      # 全部装
# 只装一个：把上一行的 yiya-13-* 换成 yiya-13-audio-cut 之类
```
没装 git 的：`winget install Git.Git`，或在本页点绿色的 Code → Download ZIP，解压后把三个 `yiya-13-…` 文件夹复制进去。

### 方式 3：不下载整个仓库，只拉一个文件夹
```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/app0922121/yiya-13-media-skills.git /tmp/yiya-media
cd /tmp/yiya-media && git sparse-checkout set yiya-13-footage-grab
mkdir -p "$SKILLS_DIR" && cp -R yiya-13-footage-grab "$SKILLS_DIR"/
```

### 装好后检查
重开你用的 AI 工具，问它「你有哪些剪辑相关的 skill？」，能说出 `yiya-13-…` 就装好了。也可以跑一下自带测试，确认脚本在你电脑上能用（和用哪个 AI 工具无关）：
```bash
python3 -I "$SKILLS_DIR"/yiya-13-audio-cut/scripts/test_audiocut.py
python3 -I "$SKILLS_DIR"/yiya-13-footage-grab/scripts/test_grab.py
python3 -I "$SKILLS_DIR"/yiya-13-footage-grab/scripts/test_sources.py
python3 -I "$SKILLS_DIR"/yiya-13-footage-edit/scripts/test_highlight.py
python3 -I "$SKILLS_DIR"/yiya-13-footage-edit/scripts/test_assemble.py
```
最后一行显示 `OK` 就是通过（没装的那个跳过）。Windows 上把 `python3` 换成 `python`、`"$SKILLS_DIR"/` 换成 `"$SKILLS_DIR\"`，另外可以多跑一个 `python -I "$SKILLS_DIR\yiya-13-footage-edit\scripts\test_platform.py"`，它会真的调用 Windows 的人脸、认字和画字功能。

### 更新、卸载
- 更新：重新 `git clone`（或在 `/tmp/yiya-media` 里 `git pull`），再 `cp -R` 覆盖一次。
- 卸载：删掉 `$SKILLS_DIR` 下对应的文件夹即可，不会留下别的东西。

## 三、单独装时各自要注意什么

| 只装这一个 | 能不能单独用 | 要注意什么 |
|---|---|---|
| audio-cut 音频剪辑 | 完全可以 | 删词规则用的 auto-cut 脚本已复制在它自己的文件夹里，不用另装 auto-cut |
| footage-grab 抓素材 | 完全可以 | 没有外部依赖 |
| footage-edit A 切高光 | 完全可以 | 自己识别、自己切 |
| footage-edit B 配素材 | 能跑，效果打折扣 | ① 口播没先粗剪的话，它会自己识别口播照样配素材，但口播里的停顿和重说不会去掉——建议先用 [yiya-13-auto-cut](https://github.com/app0922121/yiya-13-auto-cut) 粗剪；② 外来素材必须在 `sources.json` 登记出处和许可，否则检查会拦下不出片。最省事是用 footage-grab 自动登记；不装它就照 [登记表格式](yiya-13-footage-edit/README.md#外来素材的来源登记) 手写。自己拍的素材不用登记 |

## 四、三个一起用的完整流程

```
① 抓素材（footage-grab）           ② 剪声音（audio-cut）
   抓访谈片段 / 找空镜 / 登记来源       播客降噪去废话、配乐
          │                                   
          ▼                                   
③ 素材剪辑（footage-edit）
   A：长访谈 → 几条竖屏高光
   B：口播（先用 yiya-13-auto-cut 粗剪）＋ 素材 → 一条成片 ＋ 剪映草稿
```

举个例子，做一条「口播＋空镜」的短视频：
1. 「帮我粗剪这条口播 ~/Movies/口播.mov」（yiya-13-auto-cut，另一个仓库）
2. 「口播里说到手冲咖啡、加班的地方，各找 3 条竖屏空镜」（footage-grab）
3. 「把刚才的素材配进粗剪好的口播」（footage-edit B）
4. 「成片配个背景音乐，音乐是 ~/Music/bgm.mp3，从 YouTube 音频库下的」（audio-cut 的配乐也能直接对视频做）

## 五、所有 skill 共同的规矩
- **原文件只读**：剪前剪后都核对原文件指纹；每次输出新版本（`final_v1`、`final_v2`…），不覆盖旧版。
- **判断交 AI，执行交脚本**：AI 只决定删哪句、挑哪段、配什么画面；时间、吸附、取景、响度都由脚本算，同样输入同样输出。
- **出片前后都有机器检查**：吃字、口型偏移、分辨率、背景音乐压低量、字幕错字、8 秒画面不变……没过就停下说清楚，不交没过的版本。
- **一定要回听回看**：报告里在你说「我听过了 / 看过了」之前一律写「人工听审未验证」。
- **版权先问**：别人的作品没授权又要发到平台，一律拦下问一句。
- **出到哪里**：设了环境变量 `YIYA_WORKSPACE` 就放在那个工作区里，没设就放在原文件旁边的新文件夹里。

## 六、局限（照实说）
- 效果评测用的是 4 条公开中文节目，只在一台 Mac 上做；结论来自工具测量和 AI 盲评，还没有真人听审和真学员试用。
- 只在 Claude Code 里实测过；Codex、WorkBuddy、ChatGPT 桌面版能不能顺利跑没验证。skill 里个别做法按 Claude Code 写（比如出完片用 `open` 自动打开文件），别的工具效果可能不一样。
- **Windows 版只在 GitHub 的 Windows 测试机上自动测过**（每次更新都跑，见仓库的 Actions 页），还没在真人的 Windows 电脑上用过；测试机上没有中文语音，识别只验证了流程能跑通。效果评测（盲评）都是在 Mac 上做的。
- Windows 上的识别器和 Mac 不同：whisper 比苹果识别更容易漏掉很轻的「嗯」「呃」，逐字时间也稍粗；Windows 的人脸和认字功能与苹果 Vision 准确率不同，而判定阈值是在 Mac 上标定的。用 Windows 时报告里的检查结果多看一眼。
- 剪映草稿没有在剪映专业版里实际打开过。
- 识别器听不出的很轻的「呃」会留在成品里（Mac 用苹果识别，Windows 用 whisper）；三人以上同框可能判错说话人；深色的烧录字幕抠不出来。
- 抖音、小红书、视频号的下载不内置（教你用 App 自带的保存，再登记）。
- 支持 macOS 26+ 和 Windows 10/11；Linux 没做（缺人脸、认字这一层）。
- 每个 skill 的 `CHANGELOG.md` 和 `evals/` 里有逐版本的问题和实测数字。

## 七、第三方
- `yiya-13-audio-cut/scripts/models/*.rnnn`：来自 richardpl/arnndn-models，由 Gregor Richards 训练；原作者在 GregorR/rnnoise-models 声明这些模型不受版权保护。
- 参考过的开源项目只借思路、没有搬代码，出处写在各 skill 的 `CHANGELOG.md` 和 `references/` 里。
- yt-dlp、ffmpeg、auto-editor、whisper.cpp（MIT）和 whisper 模型（OpenAI 发布，MIT）需自行下载，各自遵循其许可。

## 八、许可
MIT，见 `LICENSE`。只覆盖本仓库的代码和文档；课程讲稿不在本仓库里，也不在许可范围内。用本工具抓取或剪辑他人作品，版权责任由使用者自负。
