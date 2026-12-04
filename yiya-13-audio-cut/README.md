# yiya-13-audio-cut · 音频剪辑

播客、录音、口播的声音交给它：降噪 → 去重说、单独的「嗯啊」、句中的「呃」和说重的字（「这个这个」→「这个」）→ 过长的停顿压短 → 音量统一到平台标准 → 要的话配背景音乐（你说话时音乐自动压低）。

[← 回到总览](../README.md) ｜ 安装方法见总览「二、安装」，只装这一个：`cp -R yiya-13-audio-cut "$SKILLS_DIR"/`

## 适合 / 不适合
- 适合：m4a / mp3 / wav 声音文件；或一条视频，只想处理它的声音、配个乐。
- 不适合：要连画面一起剪的口播视频 → 用 [yiya-13-auto-cut](https://github.com/app0922121/yiya-13-auto-cut)（视频按字剪会对不上口型）；去网上找音乐 → footage-grab。

## 怎么用：直接跟 AI 说

**1. 剪一期播客**
> 帮我把这期播客剪一下 ~/Desktop/第12期.m4a

它只会问一句「发哪里」：播客平台（音量统一到 -16 LUFS）还是抖音、视频号这类短视频（-14 LUFS）。其余全按默认先出一版，不来回问你。

**2. 只降噪、统一音量，不剪内容**
> 这段录音杂音很大，帮我降个噪，内容别动

**3. 听完觉得剪多了**
> 第 3 条别删

报告里每处剪掉的地方都有编号。说哪条别删，它就恢复那一条再出新一版（旧版留着），并记住这个词，下次不再删。

**4. 配背景音乐**
> 给成品配上 ~/Music/bgm.mp3，这首是从 YouTube 音频库下的

它会先问清音乐从哪来、许可是什么（剪映、抖音曲库的音乐只能在抖音用，发别处会提醒）。说话时音乐比人声低约 12 dB，停顿 1.5 秒以上的地方抬起来一点，结尾 2 秒渐弱。给的是视频的话，出配好乐的 mp4，画面不重新编码。

## 你会拿到什么
| 文件 | 是什么 |
|---|---|
| `final_v1.m4a`（或 mp3 / wav） | **要上传的成品** |
| 「剪掉的部分」合集 | 被剪掉的每一段连起来，每段报编号，先听它最快 |
| 报告 | 剪了几处、为什么剪；降噪前后的杂音分贝；音量和峰值实测；每个剪点前后有没有吃字 |
| `mix_v1.*` | 配好乐的版本（要配乐时才有） |

文件会自动打开。原文件从不改动。

## 它替你守住的几件事
- **不吃字**：每个剪点前后 1 秒都重新听写对一遍字，少了字就撤回那一刀；修一轮还吃字就不出成品，告诉你是哪几处。
- **先听写再交**：成品会整条再听写一遍，还剩重说、该留的句子不见了，都会停下来。
- **数字是实测的**：响度、真峰值、底噪、音乐比人声低多少，都是测出来的数。
- **拿不准的不删**：对谈里的「嗯」「对」常是在回应，拿不准就列进「请你决定」，默认不删。

## 手动跑脚本（给想自己控制的人）
```bash
S="$SKILLS_DIR"/yiya-13-audio-cut/scripts      # SKILLS_DIR 见总览「二、安装」
python3 -I $S/audiocut.py clean 第12期.m4a --out work      # 降噪＋识别，出 candidates.md 和 decisions.json
#   只降噪不剪：加 --no-cut；觉得笑声被吞：加 --model bd
#   你（或 AI）按 candidates.md 改 decisions.json，决定删哪些
python3 -I $S/audiocut.py render work --target podcast     # 出成品；短视频用 --target short；--format m4a|mp3|wav
python3 -I $S/audiocut.py check work                       # 再听写一遍、逐剪点对字、实测响度
python3 -I $S/audiocut.py undo work 3                      # 恢复第 3 条，再 render 出新一版
python3 -I $S/audiocut.py mix work/final_v1.m4a --bgm bgm.mp3 --source "YouTube 音频库" --license "YouTube 音频库许可" --target short
```
Windows（PowerShell）：先 `$S = "$SKILLS_DIR\yiya-13-audio-cut\scripts"`，再把上面命令里的 `python3` 换成 `python`、`$S/` 换成 `$S\`。
降噪默认用 RNNoise（随 skill 带了模型）。已经自己装好 DeepFilterNet 的 `deep-filter` 命令时，可加 `--engine deepfilter`，更干净，但慢约 7 倍。

## 没有电脑 / 只有手机剪映
跟 AI 说「我只有手机剪映」，它会照 `references/phone-steps.md` 带你做：剪映「音频降噪」→「剪口播」清停顿语气词 → 把文字贴给 AI，它告诉你重说留哪遍、哪句跑题，给一张从后往前删的操作单 → 加 BGM 调到人声的 20%–30%。手机上测不了分贝，全靠耳朵。

## 局限
- 识别器没听出来的很轻的「呃」会留在成品里，所以一定要回听。Windows 上用的是 whisper，比 Mac 的苹果识别更容易漏掉这种轻声。
- 多人对谈只有一条音轨时分不出谁在说话。
- 降噪太狠会有「水下声」：默认模型偏保守，嫌发闷就换 `--model bd` 比一比。
