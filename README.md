# 第13课剪辑三件套 · 中文音频剪辑 / 抓素材 / 素材剪辑 skill

给 Claude Code 用的三个 Agent Skill，面向中文自媒体新手，全部在本机跑：

| skill | 做什么 |
|---|---|
| `yiya-13-audio-cut` | 播客、录音、口播的声音：降噪（RNNoise）→ 去重说、句中「呃」和说重的词 → 压停顿 → 两遍响度（播客 -16 LUFS、短视频 -14）→ 配乐说话时自动压低约 12 dB。每个剪点前后都对一遍字，剪掉字就不出片。 |
| `yiya-13-footage-grab` | 给链接或节目名＋时间段，只抓需要的那一段（YouTube、B 站、小宇宙单集），首尾吸附到整句；找免版权空镜（Pixabay 等，需要自己的 key）；每条素材自动登记来源、许可和风险档——别人的作品没有授权又要发到平台，一律拦下问一句。 |
| `yiya-13-footage-edit` | A 切高光：长访谈、直播回放 → 读完整份逐字稿挑 3–6 段 → 切点吸附整句 → 钩子句挪到开头 → 竖屏跟着说话人取景 → 校对字幕后烧录，每条出机检报告。B 配素材：口播＋一堆素材 → 逐句配 B-roll、8 秒不变画面就报、只盖露脸说话镜头、出成片和剪映草稿。 |

本仓库是课程《一万种人生·自媒体篇》第 13 课的配套工具。文中的 `L数字` 是课程讲稿的行号，讲稿原文不在本仓库里，相关处已改写成自己的话。

## 设计原则
- **判断交模型、执行交脚本**：模型只写挑哪几句、配什么画面；时间、吸附、取景、响度、检查都由脚本算，同样输入同样输出。
- **原片只读、版本只增**：剪前剪后核对原片指纹，每次出新版本，删了旧版也不重号。
- **先验后出**：出片前后都有机检（吃字、口型偏移、分辨率、BGM 压低量、字幕错字、8 秒不变画面），没过就停下说清楚。
- **版权先问**：来源自动登记；没授权又要发布＝红档拦下。

## 需要
- macOS（苹果中文语音识别需要 macOS 26；人脸和文字识别用系统自带的 Vision）
- `brew install ffmpeg auto-editor yt-dlp`
- Python 3.10+（只用标准库）
- 配素材（B 路线）前先用 [yiya-13-auto-cut](https://github.com/app0922121/yiya-13-auto-cut) 粗剪口播；`footage-edit` 里的 `autocut.py`、`avsync.py` 是它的同步副本。

## 安装
```bash
git clone https://github.com/app0922121/yiya-13-media-skills.git
cp -R yiya-13-media-skills/yiya-13-* ~/.claude/skills/
```
然后在 Claude Code 里说「帮我把这段播客降噪剪一下」「把这期访谈切几条竖屏高光」「给这段口播配素材」。

## 只装其中一个也行
每个文件夹都带齐了自己要用的脚本，只拷要用的那个即可：
```bash
cp -R yiya-13-media-skills/yiya-13-audio-cut ~/.claude/skills/
```

| 只装这一个 | 能不能单独用 | 要注意什么 |
|---|---|---|
| `yiya-13-audio-cut` 音频剪辑 | 完全可以 | 用到的 auto-cut 脚本已复制在自己文件夹里，不用另装 auto-cut |
| `yiya-13-footage-grab` 抓素材 | 完全可以 | 没有外部依赖 |
| `yiya-13-footage-edit` A 切高光 | 完全可以 | 自己识别、自己切 |
| `yiya-13-footage-edit` B 配素材 | 能跑，效果打折扣 | ① 没先用 auto-cut 粗剪的话，它会自己识别口播照样配素材，但停顿和重说不会去掉；② 外来素材必须在 `sources.json` 登记出处和许可，否则检查拦下不出片——最省事是用 footage-grab 自动登记，不装就照格式手写（自己拍的素材不用登记） |

## 测试
```bash
python3 -I yiya-13-audio-cut/scripts/test_audiocut.py
python3 -I yiya-13-footage-grab/scripts/test_grab.py
python3 -I yiya-13-footage-grab/scripts/test_sources.py
python3 -I yiya-13-footage-edit/scripts/test_highlight.py
python3 -I yiya-13-footage-edit/scripts/test_assemble.py
```

## 局限（照实说）
- 效果评测用的是 4 条公开中文节目，只在本机做；结论来自工具测量和 AI 盲评，还没有真人听审和真学员试用。
- 剪映草稿没有在剪映专业版里实际打开过。
- 苹果识别听不出的轻「呃」会留在成品里；三人以上同框可能判错说话人；深色烧录字幕抠不出来。
- 抖音、小红书、视频号的下载不内置。
- 每个 skill 的 `CHANGELOG.md` 和 `evals/` 里有逐版本的问题和实测数字。

## 第三方
- `yiya-13-audio-cut/scripts/models/*.rnnn`：来自 richardpl/arnndn-models，由 Gregor Richards 训练；原作者在 GregorR/rnnoise-models 声明这些模型不受版权保护。
- 参考过的开源项目只借思路、没有搬代码，出处写在各 skill 的 `CHANGELOG.md` 和 `references/` 里。
- 下载工具 yt-dlp、ffmpeg、auto-editor 需自行安装，各自遵循其许可。

## 许可
MIT，见 `LICENSE`。只覆盖本仓库的代码和文档；课程讲稿不在本仓库里，也不在许可范围内。用本工具抓取或剪辑他人作品，版权责任由使用者自负。
