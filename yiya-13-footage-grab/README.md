# yiya-13-footage-grab · 抓素材

把剪辑要用的素材拿到手，并且每条都登记清楚来源和版权风险：
- 给链接＋时间段：只抓那一段（YouTube、B 站、小宇宙单集），首尾自动扩到整句；可以只要声音或只要字幕。
- 只说节目名＋话题：在这个节目的全部期数里找那一期，找不准就停下来让你挑。
- 给一句口播：去免费素材库找 3–5 条竖屏空镜候选。
- 自己存的文件：帮你补登记来源。

[← 回到总览](../README.md) ｜ 安装方法见总览「二、安装」，只装这一个：`cp -R yiya-13-footage-grab "$SKILLS_DIR"/`

额外需要：yt-dlp（Mac `brew install yt-dlp`；Windows `winget install yt-dlp.yt-dlp`）。Windows 上要用浏览器登录信息时，Chrome / Edge 常读不出，优先用 Firefox。

## 怎么用：直接跟 AI 说

**1. 抓一段**
> 下这条 B 站视频的 1 分到 1 分半 https://www.bilibili.com/video/BV…

> 把这期播客第 30 分钟那段给我，只要声音

> 把这条 YouTube 视频的字幕扒下来

它会问一句「这段你打算怎么用：评论它 / 拿到了作者授权 / 只是自己学习？」，用来判版权风险档。

**2. 只记得节目名**
> 把「声东击西」讲 Zoom 安全那期的开头给我

同名节目不止一家，或者没有一期刚好对上，它会把候选列出来让你挑，不会替你猜。

**3. 找空镜（B-roll）**
> 口播里说「每天早上手冲一杯咖啡」，给我找 3 条竖屏空镜

它先把这句话改写成搜得到的画面词（中英各一），再去素材库搜：默认竖屏、5 秒以上，剔除 AI 生成和付费素材。

**4. 抖音、小红书、视频号的视频**
> 这个抖音视频怎么存下来用？

这几个平台不内置下载。它会教你在 App 里「分享 → 保存本地」，存好后说「帮我登记一下来源」。

## 素材库钥匙（找空镜用）
| 素材库 | 要不要钥匙 | 怎么拿 |
|---|---|---|
| Pixabay | 要（免费） | 在 pixabay.com 注册后到 API 页面拿，**推荐** |
| Pexels | 要（免费） | 截至 2026-12-04 官网写着暂停发放新钥匙；已有的可以用 |
| Coverr | 要 | coverr.co 申请 |
| Mixkit | 不要 | 没有接口、靠读网页，其条款禁止脚本批量下载，所以**每次都要你当次同意**才用 |

钥匙只用环境变量，例如在终端里 `export PIXABAY_API_KEY=你的钥匙`（Windows PowerShell：`$env:PIXABAY_API_KEY='你的钥匙'`）后，在同一个窗口里打开你用的 AI 工具。不要写进任何文件。一个钥匙都没有时，它会让你三选一：注册 Pixabay、这次同意从 Mixkit 拿、或者照步骤自己下。

## 你会拿到什么
- 素材文件，默认放在 `footage/` 文件夹。
- `sources.json` 来源登记表：链接、作者、许可、署名要求、用了第几秒到第几秒、用途、**风险档**：
  - 🟢 绿：可以用，记得署名。
  - 🟡 黄：发布前再看一眼。属于引用评论的，要写出处，只用说明问题需要的那一段。
  - 🔴 红：先别进成片。包括别人的作品没授权又不是引用评论、整段搬运、影视综艺、付费内容、只供个人学习、音乐用出了授权平台。
- 发布时要贴的署名清单。

## 它的底线
- 不碰付费课程、会员内容、付费播客，不绕过付费墙或 DRM。
- 要用你浏览器的登录信息时，每次都先问，你同意才用，下次重新问。
- 给了时间段就只交那一段。
- 风险档按固定规则表算（`scripts/sources.py` 里的 RULES），法条原文出处写在 `references/copyright.md`。

## 手动跑脚本
```bash
S="$SKILLS_DIR"/yiya-13-footage-grab/scripts      # SKILLS_DIR 见总览「二、安装」
python3 -I $S/grab.py fetch "<链接>" --section 30:00-31:30 --out footage --purpose 引用评论   # 加 --audio-only / --subs-only
python3 -I $S/grab.py resolve "节目名" --episode "关键词1 关键词2"                         # 找某一期
python3 -I $S/stock.py search --en "pour over coffee" --zh "手冲咖啡" --n 4 --out footage/broll --line "这句口播原话"
python3 -I $S/grab.py register 我存的.mp4 --platform 抖音 --url "<分享链接>" --author "<作者>" --purpose 引用评论
python3 -I $S/grab.py register 自己拍的.mov --platform 自有 --purpose 自有
python3 -I $S/sources.py show footage/sources.json                         # 看登记表和风险档
python3 -I $S/sources.py set footage/sources.json S001 purpose=引用评论 quote_ok=是   # 改用途，风险档自动重算
python3 -I $S/sources.py credits footage/sources.json                      # 出署名清单
```
Windows（PowerShell）：先 `$S = "$SKILLS_DIR\yiya-13-footage-grab\scripts"`，再把上面命令里的 `python3` 换成 `python`、`$S/` 换成 `$S\`。

## 局限
- 抖音、小红书、视频号不内置下载。
- 网络走代理时分段下载常失败，会自动退回「整条低清下载再本地截」，画质最高 480p，放进竖屏会糊，交付时会说明。
- 切点绝大多数落在整句上，少数只能按停顿切，会请你听一下头尾。
- 小宇宙只支持单集链接。
