# CHANGELOG · yiya-13-audio-cut

## 1.3.0 · 2026-12-04（Windows 版）
- **Windows 版**（同一份代码，脚本自己认系统）：新 `scripts/oscompat.py`（正本在 yiya-13-auto-cut，副本勿手改）。
  - 识别：Windows 没有苹果识别，改用 whisper.cpp 的 `whisper-cli -ml 1` 逐字识别＋模型（放 `~/.yiya/whisper/`，或 `YIYA_WHISPER_MODEL`）。auto-editor 自带的 whisper 只在空格处分词，中文整句才一行，没法按字剪（本机实测 11.6 秒一行），所以不用它。
  - whisper 按字节切词，一个汉字会拆在两行：`read_words` 把字节接回去（只接「结尾缺字节」，中间坏字节直接丢，不连累后面）。
  - 提示词带简体、全角标点和「嗯、呃」：本机对照实测，标点从半角变全角、断句更准，语气词保留。
  - Windows 的 Python 默认按 GBK 读写：入口脚本没开 UTF-8 模式就带 `-X utf8` 重跑自己；ffmpeg 滤镜里的 `C:\` 路径改写成 `C\:/`，concat 清单统一正斜杠。
  - 设了 `YIYA_WHISPER_MODEL` 时 Mac 上也走 whisper（老系统可用，也用来在 Mac 上测 Windows 的识别路线：audio-cut clean→render→check 全过）。
  - 验证：GitHub Windows 测试机（`.github/workflows/windows.yml`，公开仓库）；没在真人 Windows 电脑上用过，测试机没有中文语音。
  - 降噪模型路径进 arnndn 滤镜前按 Windows 改写。

## 1.2.0 · 2026-12-04（专业审 P0 ×2、新手画像 P0 ×1；底稿 `（本机评测底稿，未公开）/fix-F8-audio.md`）
- **剪掉实词（A-P0-1）**：引擎（auto-cut 1.2.1）静音门槛按素材自适应、段尾不收进字。**每一个剪点都对字**（`wordcut.joint_checks`，句级压停顿／删整句和字级都算）：剪点两边各 1 秒内计划保留的字 vs 成品同一处（整条识别＋单截识别，两种都少 ≥2 字＝吃字；英文数字一串算一个字）。render 时句级吃字的那处按原边界重出、字级撤回，修一轮还吃字就不出成品；`check` 对成品再查一遍；报告末尾列全部剪点的对字表，开头写「每一个剪点都对过字：N 个（句级 x、字级 y）」，不再只写字级 3 刀。
  - 证据：旧版成品（eval/refix/audio，15 个剪点）用新检查回放，只有吃字那一处报 ❌，其余 14 处 ✅。重跑（eval/refix2/audio）：独立转写成品 158–178 秒＝「…手机和平板电脑这个使用场景。这个也是这个圆真跳出来…」，原文件同处也是「使用场景」（降噪后第一遍识别成「视频」）；10 个剪点全部 ✅，check 通过，-16.48 LUFS / -1.81 dBTP。代价：门槛降低后有 5 处停顿里测到没认出字的声音，按 auto-cut 规则原样留着、报告请学员听（剪后 236 秒，旧版更短但吃了字）。
- **BGM 统一一个数（A-P2-1）**：`mixlib.BGM_UNDER_DB = -12`、`BGM_UNDER_OK = (10.5, 14.0)`、`BGM_GAP_DB = -5`，依据课稿 L2384「主声音的 20%–30%」＝20·log10(0.30/0.20)＝-10.5/-14.0 dB。`mix` 的 pass 改为 10.5–14 两头都卡，没落进就差多少补多少自动再混一次。footage-edit 的文档和 assemble.py 仍写 12–15／-13（本次任务不改 footage-edit，见底稿待办）。
- **BGM 真素材第一次实测（P0-2）**：4 分钟成品＋合成 60 秒 BGM：说话段低 12.0 dB（逐段中位、最差都是 12.0），-14.06 LUFS / -2.35 dBTP；这条成品停顿都压短了，BGM 全程不抬。同一人声插两个 3 秒停顿：过渡处低 5.0 dB（抬起 7 dB），压下 10–90% 0.06 秒、抬起 0.40 秒。循环接缝无爆音，每个接缝有一个 5 ms 小坑，需人耳确认。测量脚本 `eval/refix2/audio/measure_mix*.py`。
- **新手前置检查（P0-3）**：SKILL 第 0 步先查 auto-editor、ffmpeg、macOS 26，缺什么、装了会改什么先说清，学员同意才装，不想装走手机路线。铁律 2 改「先出再听」：开剪前只问发哪里，先出成品＋「剪掉的部分」，听完再说哪条别删。报告、话术不出现「崩溃」；收尾说清哪个文件是要上传的成品，下一步用学员能照说的一句话，不写 skill 英文名。
- `window_rms` 挪进 avsync（副本），audiocut 从那里导入。测试 34 → 38 条（剪点对字抓到吃字／删掉的整句不算该有的字／英文串算一个字、BGM 数与课稿换算一致）。cases.json 加「缺软件先问」用例（8 条）。

## 1.1.0 · 2026-12-04
- 修评测短板（学员说「把嗯啊和说重了的地方去掉」，1.0 只删了 1 处单独的「呃」，裸跑删了 2 处句中「呃」＋2 处叠词口吃）：新增 `scripts/wordcut.py`，纯音频**句中按字删**——默认删句中独立的 嗯呃额唔（<0.6 秒；「啊」前后都停顿才删）、紧挨着的 1–3 字叠词口吃（删前一遍）；单独的 这个/那个/就是/对吧/然后 只列出请学员听。规则见 references/sound-rules.md §6b。
- 剪点：10 ms 能量包络切发声块、字按顺序对到块上（识别时间会漂），剪点落在发声块边缘 ±150 ms 内能量最低处，15 ms 交叉淡化。剪后整条重识别补漏掉的语气声；每刀单独识别剪掉的那段＋前后 1 秒剪前剪后比字，吃字就撤回改成「请你听」。
- decisions.json 新增 word_drop / word_ask / word_listen / word_keep / words_sha；报告和「剪掉的部分」按时间把整句删除和字级删除合并编号；`undo` 按合并编号（句级仍交 autocut.undo）。`check` 多报 fillers_left。
- autocut.py、avsync.py 副本未改（auto-cut 视频路线不按字删，有口型问题）。
- 测试 15 → 34 条。真素材（eval/inputs/podcast_noisy_4min.m4a）：剪后重识别独立「呃／嗯」0 个（裸跑 0、旧版 0 但只删了 1 处）；字级 3 刀前后 1 秒整条重识别少字 0；-16.48 LUFS / -1.81 dBTP。底稿 `（本机评测底稿，未公开）/fix-F1-audio.md`。

## 1.0.0 · 2026-12-03
- 新建。课稿收音（L2228–2233）＋三层声音（L2382–2387）＋技巧四声音节奏（L2439–2445）＋加 BGM 操作（L2478）。
- `scripts/audiocut.py`：clean（48k 单声道 → 高通 80Hz → RNNoise 降噪 → 先降噪再识别 → auto-cut 找候选）/ render（auto-cut 引擎剪，剪点 15ms 交叉淡化 → 轻压缩 → 两遍响度，播客 -16/-1、短视频 -14/-1.5）/ check / undo / mix（按说话区间画 BGM 音量线，实测说话段 BGM 比人声低多少 dB；BGM 必须登记来源和许可）。
- `scripts/mixlib.py`：共用接口正本（measure / normalize / speech_ranges / duck_mix），副本由 tools/sync_shared.py 复制进 yiya-13-footage-edit。
- `scripts/autocut.py`、`avsync.py`：yiya-13-auto-cut 正本的副本（勿手改）。auto-cut 1.2.0 为本 skill 加了纯音频出音频、剪点交叉淡化、苹果识别崩溃时分段重认、离剪点远的句子不因识别抖动拦下。
- 降噪模型 `scripts/models/bd.rnnn`、`sh.rnnn`：复制自 richardpl/arnndn-models（提交 0fda24c，2020-12-04），sha256 分别为 ae3f7411…a17b、70bb6685…dec0。**许可核对**：该仓库没有 LICENSE 文件，README 只写「std.rnnn 来自 Xiph RNNoise，其余由 Gregor Richards 训练」；原作者仓库 GregorR/rnnoise-models 的 README（2026-12-03 打开核对）原文：「none of this work is creative and thus none of it is subject to copyright」（作者声明不受版权保护，tools/ 目录和 README 本身除外）。bd＝beguiling-drafter（录音噪声＋人声），sh＝somnolent-hogwash（录音噪声＋语音）。std（Xiph BSD-3）没有随带。
- 外来做法（只借思路，不含代码文本）⚪：两遍响度预判退回 dynamic——slhck/ffmpeg-normalize（MIT）；「测一次＋固定增益＋限幅」——joeseesun/subcast（AGPL-3.0，只学机制）；三档删除建议、改前先批准——soanseng/podcast-use（MIT）；只在最终混音上做响度、按说话区间压低——Auphonic 多轨算法文档；DeepFilterNet（MIT/Apache-2.0）只在学员自装并在 PATH 里时调用。调研底稿 `（本机评测底稿，未公开）/notes/R1-audio.md`。
- 降噪默认 sh 模型（调研建议播客用 bd，真素材加噪实测推翻：bd 对宽带沙沙声几乎不降）。
- 测试 15 条（scripts/test_audiocut.py）；端到端结果见 evals/results-2026-12-03.md。
