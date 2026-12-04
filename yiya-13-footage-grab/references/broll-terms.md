# 画面词怎么写、素材库 key 怎么申请

> 什么时候读：B 路线写搜索词之前；学员问怎么申请 key、没有 key 怎么办时。

## 1 把口播句子写成「搜得到的画面词」⚪ 机制借 harry0703/MoneyPrinterTurbo（MIT）app/services/llm.py 的关键词提示，文字自写
- 每句口播写**一组**：中文一个、英文一个，都是 1–4 个词的短语。
- 写**看得见的东西**：人物、物体、动作、场景。总是带上主体（「手冲咖啡 特写」，不是「特写」）。
- **抽象词先改成具体画面**：焦虑 → 深夜加班的人、台灯下揉眼睛；成长 → 孩子学走路、树苗发芽；效率 → 快速打字的手、待办清单打勾。
- 英文搜 Pexels、Coverr 比中文稳；中文词同时用于 Pexels（locale=zh-CN）和 Pixabay（lang=zh）。
- 按口播顺序写：前面的词对前面的画面。课稿口播说到某个词时换成相关素材，不只拍正脸（L2433），一条视频里关联素材别超过 5–6 次（L2438），不要每句都配。
- 例：「我每天早上都要先来一杯手冲」→ 中：手冲咖啡 特写｜英：pour over coffee close up。

## 2 脚本怎么挑（scripts/stock.py，只执行不判断相关性）
- 默认竖屏、≥5 秒；剔除 AI 生成（Coverr 用官方过滤参数、Pixabay 按标签）和付费素材（Coverr Premium 带水印）。
- 清晰度挑长边最接近 1920 的那一档，不拿 4K（大、慢、剪映手机端吃力）。
- 几家轮流取，竖屏不够就用横屏补位并标「要裁成竖屏」。相关不相关由你看缩略图或打开文件判断，跟学员确认。
- **没有 key → Mixkit**（不用注册，只认英文词）：竖屏时先搜「词＋vertical」再搜原词；网站的竖屏筛选不准，所以先下 360p 小预览用 ffprobe 量真实宽高，再下长边最接近 1920 的那档，成片再量一次，不合要求就删。
- **同一套布景去重**（固定规则，scripts/stock.py same_set）：①预览地址里作品编号差 ≤5 且上传时间差 ≤15 分钟（同一批拍的）；②第 1 秒画面缩成 8×8 的哈希差 ≤10 位（几乎同一画面）。命中就先跳过，不够数才补上，登记 note 写「和 mixkit-xxx 是同一套布景」。实测：Chemex 两条（100343/100345）由①认出；只靠②认不出（差 17 位，和不相干的片子差 16 位一样），所以②只抓几乎一样的画面。

## 3 免费 key（网站发的「钥匙」）：新手怎么拿、拿到后怎么用（核查 2026-12-04）
| 库 | 怎么拿 | 额度 | 环境变量 |
|---|---|---|---|
| Pixabay（**没 key 时推荐**） | 打开 https://pixabay.com/api/docs/ → Sign up 注册（有号点 Login）→ 登录后回到这页，「key」那一行后面的字母数字就是（官网原话「Please login to see your API key here」，2026-12-04 核） | 每 60 秒 100 次 | `PIXABAY_API_KEY` |
| Pexels | **2026-12-04 官网写着「New API key issuance is currently paused and cannot be requested」**（https://www.pexels.com/api/ ），新学员拿不到；以前拿过的照样能用 | 每小时 200 次、每月 2 万次 | `PEXELS_API_KEY` |
| Coverr | https://coverr.co/developers → 登录 → Profile → API → 新建应用（2026-12-03 核；免费 API 必须署名 Coverr） | 免费每小时 50 次 | `COVERR_API_KEY` |
- **新手不用碰终端**：学员把 key 直接发在对话里就行。你只在这一次命令前面临时带上：`PIXABAY_API_KEY='<key>' python3 -I scripts/stock.py search …`，**不写进任何文件**（不写 .zshrc、不写笔记、不写登记表；脚本本身也不把 key 写进缓存或输出，有测试）。
- 用完告诉学员一句：「这串钥匙已经出现在我们的聊天记录里了。介意的话可以作废换新：Pixabay 官网没写能不能自己作废重建（我没查到原文），可以在账号里找找或者重新注册一个号；Pexels 的钥匙不能自己改，要发邮件给 info@pexels.com 申请作废换新（据 Pexels 帮助中心检索摘要，原页 403 未打开，未核原文）。」
- 会用终端、想长期有效的学员：自己 `export PIXABAY_API_KEY=…` 或写进 `~/.zshrc`。这是改学员电脑的配置，由学员自己动手，你只说明怎么做，不替他写。
- 状态：本 skill 写好时三家 key 都还没有，真实接口**未测**，只用假数据测过解析和登记。Mixkit 不用 key，2026-12-04 真跑「coffee」拿到 3 条 1080x1920。

## 4 自动搜不成时的手动做法
`python3 -I scripts/stock.py manual --en "<英文词>" --zh "<中文词>"` 打出：
0. Mixkit 搜索页（不用注册）：点开作品页看下载选项尺寸，宽小于高的才是竖屏；许可要写「Stock Video Free License」。
1. Pexels 中文搜索页（带竖屏筛选），中文不准换英文词；记下作者和作品页链接。
2. Pixabay 中文搜索页（网页不能筛竖屏，自己挑；带 AI 生成标的不要）。
3. Coverr 搜英文词（带 Premium 的是付费的，不要）。
4. 剪映 App 素材库搜同一个词（课稿素材可以直接在剪映贴纸库按关键词搜（L2438）），这类素材按剪映规则只在剪映里用。
下载后用 `grab.py register … --platform Pexels --license "Pexels License" --license-url … --license-checked <今天> --commercial 可 --purpose 素材库 --attribution "Video by <作者> on Pexels（<链接>）"` 登记。
