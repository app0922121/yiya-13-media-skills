# 学员工作区契约（skill 之间靠它串起来）

> ⚪ 推导：课稿没有规定文件格式。本契约是为了让 14 个课时 skill 能接力、能被 `yiya-workflow` 编排、能被 `status.py` 机械判断进度。**格式是硬约定，改动要同步 status.py。**

## 位置
默认 `~/yiya-workspace/`。学员指定别的路径时用学员的；环境变量 `YIYA_WORKSPACE` 优先。
不存在时：由 `yiya-workflow` 用 `scripts/init_workspace.py` 建；单独调用某课 skill 时，该 skill 自己按本契约的模板新建所需文件（模板在 `skills/yiya-workflow/assets/`；课时 skill 和课级包里是各自的 `shared/` 副本）。

## 单独安装
学员可能只装了某一个课时 skill：每个 skill 自带 `shared/`（本契约和模板的副本）。新建任何工作区文件都照 `shared/` 里的模板，不自己发明格式；没有工作区、学员也不想建时，产物在对话里交付，并告诉学员该存成哪个文件。

## 目录
```
yiya-workspace/
  account.md                 账号档案（第1、2、3、4、11、14课写入各自章节）
  benchmarks/<slug>.md       对标拆解报告，每个对标账号一份（第3课）
  topics.md                  选题管理表（第4课建；第5课取题；第14课回写）
  cut-prefs.json             yiya-13-auto-cut 学员保留词表（撤销过的语气词、短句，下一条不再删）
  contents/<YYYYMMDD-slug>/  一条内容一个目录（第5–14课）
    card.md                  内容任务卡：状态与索引
    title.md                 yiya-05-title 标题
    cover.md                 yiya-05-cover 封面文案与构图（可选，不卡阶段）
    test-plan.md             yiya-10-review-test-plan 测试方案与测试记录（只测评类）
    opening.md               yiya-06-opening 开头
    script.md                yiya-07/08/09/10 脚本（四选一）
    critique.md              yiya-11-script-critique 找茬与独立复述记录（可选）
    final.md                 yiya-11-ai-rewrite 定稿
    shoot.md                 yiya-12-shooting-plan 拍摄方案
    cut-list.md              yiya-13-rough-cut 粗剪删词清单，或 yiya-13-auto-cut 剪完写的同格式清单（可选）
    cut/                     yiya-13-auto-cut 工作目录：识别结果、decisions.json、cut_vN.mp4、removed_vN.mp4、report_vN.md（原片不放这里、不被改）
    edit.md                  yiya-13-edit-plan 剪辑方案与时间线
    publish.md               yiya-13-publish-pack 发布前自检、逐平台发布包、发布记录
    review.md                yiya-14-data-review 单条复盘
    data*.json               yiya-14 后台原始数据
  practice/camera-practice.md  yiya-12-camera-practice 镜头感练习计划（与具体某条内容无关）
  contents/<目录>/transcript.md  口播逐字稿（学员拍完后放这里；yiya-13-rough-cut 读它）
  review-log.md              复盘台账（第14课每复盘一条追加一行）
  batch-reviews/<YYYYMMDD>.md 批量分析（第14课，台账 ≥10 行时）
```

## 状态写法（status.py 按字面匹配）
**每个产物文件第一行之后、正文之前**有且只有一行（card.md 例外：它的「状态」行不用维护，进度看「阶段」）：
```
状态：未开始 | 草稿 | 学员已确认
```
- skill 写完只能写「草稿」；学员明确说"就这个/确认/定了"之后才改成「学员已确认」
- `account.md` 的 §3 对标额外允许「暂缓」：学员暂时拿不出任何对标数据、选择先往下走时用；W1 可以继续，成果清单不打勾，拿到数据后回第3课补

## 【待补】的规矩（status.py 会数）
- 缺真实信息一律写成以「【待补」开头的占位，例如【待补：辞职那天为什么哭】
- **final.md「## 定稿正文」一节里还有【待补】时不得标「学员已确认」**（修改记录等其他节提到【待补】不算）；学员坚持带缺口定稿，就保持「草稿」并在正文首行写明缺什么——status.py 会把这条内容挡在「已定稿」之前
- yiya-12、yiya-13 各 skill 开工前先数 final.md 定稿正文的【待补】，有就停下，指回 yiya-11-ai-rewrite
- **已拍完例外**：内容目录里已有 `transcript.md`（学员已经拍完）时，录下来的话就是事实——第13课各 skill 以逐字稿为准往下做，定稿缺口只在产物开头列出提醒，不拦；闸门的本意是拍之前挡住半成品
- 定位（§2）、主页（§4）里有【待补】时可以确认，但成果清单不打勾，status.py 会持续提醒
- `account.md` 例外：**每个 `## ` 章节标题的下一行**各有一行 `状态：…`

## account.md 固定章节（标题一字不改）
```
# 账号档案
## 1 账号类型      ← 第1课
## 2 定位          ← yiya-02-positioning（定位句、外显标签、用户画像、问题区、关键经历）；yiya-02-identity-iceberg 在本章末尾追加「### 冰面之下」（内隐标签、分析角度、风格、极致差异、记忆点），不另起 ## 章节
## 3 对标          ← 第3课（三个对标的名字、类型、链接、拆解报告路径、课稿 L565–568 的三项摘要：核心选题方向、内容结构模板、增长预期）
## 4 主页          ← 第3课（昵称、头像、背景图、简介、置顶）
## 5 栏目          ← 第4课（栏目名、方向、频率、比例）
## 6 表达风格      ← yiya-11-voice-profile（样本、常用说法、缺席信号、明令禁止、暂定观察）
## 7 复盘规律      ← 第14课（批量分析得出的优势/短板方向，逐次追加）
```

## topics.md
第一行 `# 选题管理表`，第二行 `状态：…`，之后一张表，表头固定：
```
| 编号 | 选题 | 栏目 | 来源方法 | 用户问题 | 内容切口 | 优先级 | 状态 | 内容目录 |
```
- 编号 `T01` 起；来源方法 ∈ 标签/产品/经典/热点/复盘回流
- 优先级 ∈ `优先 | 待定`：第4课请学员圈 3 条写「优先」（对应课稿第5课 L953）
- 行状态 ∈ `待做 | 已立项 | 已发布 | 已复盘`；已立项后「内容目录」填 `contents/<目录名>`

## card.md（内容任务卡）
```
# 内容任务卡：<选题>
状态：草稿
- 选题编号：T03
- 内容类型：故事 | 观点 | 教程 | 测评 | 其他   ← 立项时就问（new_card.py --type），测评类才能先走测试方案
- 形式：视频 | 图文                         ← 图文笔记定稿后不拍不剪，直接 yiya-13-publish-pack
- 栏目：<new_card.py 从选题表带过来>
- 内容任务：流量型 | 涨粉型 | 转化型 | 待定      ← 第5课开工时先问学员定（课稿第14课：先搞清楚这条内容的任务）
- 待验证：<第5课写：标题承诺里材料还撑不住的具体事实；第11课核对后清空>
- 上条复盘要求：<new_card.py 自动从最近一份 review.md §6 抄来的那句「下一条保持…只把…」；只沿用到同栏目，不同栏目写「不沿用」；没有就留空>
- 目标平台：抖音 | 小红书 | 视频号（可多选）
- 阶段：<见下>
- 发布日期：
- 发布链接：
- 更新：YYYY-MM-DD
```
**阶段**（只能前进；按顺序）：
`已立项 → 标题已定 → 开头已写 → 脚本初稿 → 已定稿 → 拍摄方案 → 剪辑方案 → 剪辑发布包 → 已发布 → 已复盘`

| 谁改 | 改成 | 条件 |
|---|---|---|
| 第一个处理这条内容的 skill | 建卡，`已立项`；同步 topics.md 该行为「已立项」 | — |
| yiya-05-title | `标题已定` | title.md 学员已确认；同时填「内容任务」（学员定不下可写「待定」，下游第一次用到时再问） |
| yiya-05-cover | 不改阶段 | cover.md 写完 |
| yiya-10-review-test-plan | 不改阶段 | test-plan.md 写完；测试记录由学员回填 |
| yiya-06-opening | `开头已写` | opening.md 写完 |
| yiya-07/08/09/10 脚本 | `脚本初稿` | script.md 写完 |
| yiya-11-ai-rewrite | `已定稿` | final.md 学员已确认且定稿正文无【待补】 |
| yiya-12-shooting-plan | `拍摄方案` | shoot.md 写完 |
| yiya-13-edit-plan | `剪辑方案` | edit.md 写完 |
| yiya-13-publish-pack | `剪辑发布包` | publish.md 写完 |
| 学员本人发布后告诉 yiya-13-publish-pack（或任一 skill） | `已发布`，填发布日期/链接；topics.md 行「已发布」 | 发布动作只由学员完成 |
| yiya-14-data-review | `已复盘`；review-log 追加一行；topics.md 行「已复盘」 | review.md 写完 |

## 立项（没有 new_card.py 时照做，逻辑与脚本一致）
1. 在 topics.md 找到这条选题的行；行状态不是「待做」且已有内容目录 → 已立项，直接用那个目录，不重复建
2. 目录名：`contents/<今天 YYYYMMDD>-<小写英文、数字、连字符短名>/`
3. 照模板建 card.md：标题行「# 内容任务卡：<选题>」；选题编号＝该行编号；栏目＝该行栏目；内容类型、形式按学员说的（没说先问）；阶段 `已立项`；更新＝今天
4. 上条复盘要求：找最近改过的一份 contents/*/review.md，取以「下一条保持」开头且含「只把」的那句；那条内容的栏目和本条相同才抄进来并注明来源，不同就写「（不沿用：最近一次复盘来自《X》栏目……）」；没有复盘就留空
5. 把 topics.md 该行状态改「已立项」、内容目录填 `contents/<目录名>`，其余格子不动

## review-log.md
第一行 `# 复盘台账`，之后一张表，**第一列固定为「内容目录」**，其余列由第14课 skill 定义并写在其 references 里。status.py 只数行数。

## 通用
- 日期一律 `YYYY-MM-DD`；目录名 ASCII（`20261017-first-rental`）
- 文件只追加或改自己负责的部分，不删别课写的内容
- 第14课的原始后台数据存同一内容目录的 `data.json`
- 学员对说法的纠正：yiya-11-ai-rewrite 在 final.md「## 修改记录」里写成以 `- 表达纠正：` 开头的一行（原说法 → 学员要的说法）；yiya-11-voice-profile 按它数同类纠正次数，满 3 次或学员明说才升级进 §6
- 多平台同发：发布日期、链接写成「抖音 2026-10-11 链接；视频号 2026-10-12 链接」；复盘台账每个平台一行（status.py 按平台分别计数）
- 缺真实信息写【待补：××】
