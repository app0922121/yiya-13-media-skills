#!/usr/bin/env python3
# 自动复制自 yiya-13-footage-grab/scripts/sources.py（正本），勿手改；改正本后跑 python3 -I tools/sync_shared.py
"""素材登记表（sources.json）：每条抓来的素材一行，没登记的不进剪辑。

正本在 yiya-13-footage-grab/scripts/sources.py；yiya-13-footage-edit 里的是副本，
由 tools/sync_shared.py 复制，副本不许手改。

接口（BUILD-BRIEF 共用接口）：
  FIELDS                      登记表字段名列表
  add(registry_path, rec)     补齐日期和编号，校验必填，算风险档，追加写 sources.json，返回整条记录
  check(registry_path, files) 哪些文件没登记，或登记了但缺必填字段 -> [{"file":…, "missing":[...]}]
  risk(rec)                   "绿" | "黄" | "红"，只按 RULES 固定规则表判
另外：risk_detail(rec) 给出命中哪条、为什么、要问学员什么；credits(registry_path) 出署名清单（发布时贴进简介）；
      update(registry_path, id, changes) 学员回答后改字段并重算风险档（改动记进 note 留痕）。

命令行：
  python3 -I sources.py check <sources.json> <文件...>
  python3 -I sources.py credits <sources.json>
  python3 -I sources.py show <sources.json>
  python3 -I sources.py set <sources.json> S001 purpose=引用评论 quote_ok=是   # 学员回答后改，风险档自动重算
"""
import datetime
import hashlib
import json
import os
import sys

# 字段（R2 调研的 20 字段精简而来 ⚪ 借 MoneyPrinterTurbo material_sources、qiaomu-cut AssetCandidate 的思路）
FIELDS = [
    "id",            # S001 起，自动编
    "file",          # 本地文件名（相对登记表所在目录）
    "kind",          # 视频 / 音频 / 字幕 / 图片 / 音乐 / 音效
    "platform",      # YouTube / B站 / 小宇宙 / 播客RSS / Pexels / Pixabay / Coverr / 抖音 / 小红书 / 视频号 / 自有 / 其他
    "source_url",    # 原始页面链接（不是下载直链）
    "title",         # 原作品名
    "author",        # 作者或频道
    "license",       # 许可名称，原样写；平台公开内容没有授权的写「未授权（平台标准许可）」
    "license_url",   # 许可原文链接
    "license_checked",  # 许可核查日期 YYYY-MM-DD（空＝没核）
    "commercial",    # 可 / 不可 / 待核
    "attribution",   # 署名文字；空＝许可不要求
    "clip_start",    # 片段在原片里的起点，秒（整条＝0）
    "clip_end",      # 片段在原片里的终点，秒
    "method",        # yt-dlp 分段 / yt-dlp 整条后本地截 / API / 手动（App 保存）
    "used_login",    # 是否用了浏览器登录态（true/false）
    "purpose",       # 引用评论 / 教学 / 仅个人学习 / 已获授权 / 自有 / 素材库 / 整段搬运 / 待定
    "publish_to",    # 打算发的平台，逗号分隔；空＝没定
    "flags",         # 固定词表里的标记：付费内容 / 影视综艺 / 仅限抖音 / AI生成 / 有可识别的人或商标
    "quote_ok",      # 引用评论三件事（适当引用、注明出处、片段不超过说明问题所需）学员确认了填「是」，否则空
    "restriction",   # 用途限制（给人看的一句话）
    "risk",          # 绿 / 黄 / 红：由 risk() 算，不接受手填
    "grabbed_at",    # 抓取日期 YYYY-MM-DD，自动填
    "sha256",        # 文件指纹，自动算（文件存在时）
    "note",
]
REQUIRED = ["file", "kind", "platform", "source_url", "author", "license", "clip_start", "clip_end",
            "purpose", "restriction", "grabbed_at"]
KINDS = {"视频", "音频", "字幕", "图片", "音乐", "音效"}
PURPOSES = {"引用评论", "教学", "仅个人学习", "已获授权", "自有", "素材库", "整段搬运", "待定"}
FLAGS = {"付费内容", "影视综艺", "仅限抖音", "AI生成", "有可识别的人或商标"}
LIBRARIES = {"Pexels", "Pixabay", "Coverr", "Mixkit", "YouTube音频库"}


def _blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def _list(v):
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").replace("，", ",").split(",") if x.strip()]


# ---------- 风险档：固定规则表（自上而下第一条命中即定档；不另造判断，拿不准的交学员看）----------
# 法条原文核对（2026-12-04，全国人大网）：
#   著作权法（2020 修正）第二十四条 http://www.npc.gov.cn/c2/c30834/202011/t20201119_308796.html
#     （二）为介绍、评论某一作品或者说明某一问题，在作品中适当引用他人已经发表的作品；
#     （六）为学校课堂教学或者科学研究，翻译、改编、汇编、播放或者少量复制已经发表的作品，供教学或者科研人员使用，
#          但不得出版发行；  → 发到抖音等平台不属于（六），所以「教学」不是放行理由。
#   民法典第一千零一十九条、第一千零二十条（全国人大常委会公报 2020 年特刊原文 PDF，
#     http://www.npc.gov.cn/wxzlhgb/c27214/gb2020/202006/P020230313538731037747.pdf ）：
#     未经肖像权人同意，不得制作、使用、公开肖像权人的肖像，但是法律另有规定的除外。
# 本课的素材都是要剪进成片发出去的：publish_to 空也按「要发布」算；真的只自己看，登记「仅个人学习」（R3，不进成片）。
QUOTE_OK = {"", "是"}  # quote_ok：学员确认「引用评论」三件事都做到了才填「是」


def _others(r, f, p):
    """别人的作品：不是免费素材库，也不是自己拍的。"""
    return r.get("platform") not in LIBRARIES and p != "自有"


def _proof(r):
    return "授权" in str(r.get("note", ""))


ASK_PERMIT = ("这段是别人的作品，你没有授权。发到抖音这类平台，不算法律里「课堂教学」那一条（著作权法第24条第六项只管"
              "学校课堂、科研，而且不能出版发行）。两条路选一条：①你有作者的授权吗？有就告诉我凭证（私信截图、合同都行）；"
              "②你是要评论或介绍这段内容吗？是的话要三件事都做到：适当引用（为了评论才用它）、成片里注明出处（作者＋作品名）、"
              "片段不超过说明问题所需。两条都不是，就换素材。")
ASK_QUOTE = ("你说是引用评论。三件事都做到了吗：①适当引用（是为了评论或说明问题才用它）；②成片里注明出处（作者＋作品名）；"
             "③片段只用说明问题需要的那一点。都做到我就登记成黄档，发布前你再看一眼；有一件做不到就换素材。")
ASK_PROOF = "你说拿到了授权：凭证是什么（私信截图、合同、邮件）？告诉我，我写进登记表，没有凭证就按没授权算。"

# (编号, 档, 条件, 为什么, 要问学员的话)
RULES = [
    ("R1", "红", lambda r, f, p: any(_blank(r.get(k)) for k in REQUIRED), "登记不全，等于来源不明", "缺的几项补上再用。"),
    ("R2", "红", lambda r, f, p: bool(f & {"付费内容", "影视综艺"}), "付费内容或影视综艺", None),
    ("R3", "红", lambda r, f, p: p in {"整段搬运", "仅个人学习"},
     "整段搬运，或只是个人学习（发到平台就不是个人学习了，著作权法第10条第1款第12项信息网络传播权）", None),
    ("R4", "红", lambda r, f, p: "仅限抖音" in f and any(x != "抖音" for x in _list(r.get("publish_to"))),
     "只限抖音的素材要发别的平台", None),
    ("R5", "红", lambda r, f, p: str(r.get("commercial", "")).strip() == "不可", "许可写明不可商用", None),
    ("R6", "红", lambda r, f, p: _others(r, f, p) and p == "已获授权" and not _proof(r),
     "说有授权，但没写授权凭证", ASK_PROOF),
    ("R7", "红", lambda r, f, p: _others(r, f, p) and p not in {"已获授权", "引用评论"},
     "别人的作品、没有授权，又不是引用评论（教学、待定都不算放行理由）", ASK_PERMIT),
    ("R8", "红", lambda r, f, p: _others(r, f, p) and p == "引用评论"
     and (str(r.get("quote_ok", "")).strip() != "是" or _blank(r.get("attribution"))),
     "说是引用评论，但学员还没确认三件事（适当引用、注明出处、片段不超过说明问题所需），或没写出处", ASK_QUOTE),
    ("G1", "绿", lambda r, f, p: p == "自有", "自己拍的", None),
    ("G2", "绿", lambda r, f, p: p == "已获授权" and _proof(r), "已获授权，写了凭证", None),
    ("G3", "绿", lambda r, f, p: (r.get("platform") in LIBRARIES and not _blank(r.get("license_checked"))
                                 and str(r.get("commercial", "")).strip() == "可" and not r.get("used_login")
                                 and r.get("kind") != "音乐" and not (f & {"AI生成", "有可识别的人或商标"})),
     "免费素材库，许可核过、可商用（照署名写）", None),
    ("Y1", "黄", lambda r, f, p: _others(r, f, p) and p == "引用评论",
     "引用评论，学员已确认三件事；发布前再看一眼", None),
    ("Y9", "黄", lambda r, f, p: True,
     "其余情况（素材库音乐、许可待核、AI 生成、有可识别的人、用了登录态）：发布前人工看一眼", None),
]

PORTRAIT = ("肖像权提醒：画面里有能认出来的真人。民法典第1019条：未经本人同意，不得制作、使用、公开他的肖像；"
            "第1020条的例外只有个人学习、艺术欣赏、课堂教学、科研、新闻报道等几种，而且要在必要范围内。"
            "发到平台前想清楚：只截说明问题需要的画面，能换成不露脸的就换。")
PORTRAIT_ASK = "画面里有能认出来的真人吗？有的话还涉及肖像权（民法典第1019条），我会在登记里标出来。"


def risk_detail(rec):
    """按 RULES 表定档，另附提醒。返回 {"risk", "rule", "why", "ask", "reminders"}。"""
    flags = set(_list(rec.get("flags")))
    purpose = str(rec.get("purpose", "")).strip()
    for rid, tier, cond, why, ask in RULES:
        if cond(rec, flags, purpose):
            break
    rem = []
    if "有可识别的人或商标" in flags:
        rem.append(PORTRAIT)
    elif rec.get("kind") == "视频" and _others(rec, flags, purpose):
        rem.append(PORTRAIT_ASK)
    return {"risk": tier, "rule": rid, "why": why, "ask": ask, "reminders": rem}


def risk(rec):
    """"绿" | "黄" | "红"：只按上面的 RULES 表判（规则说明写在表里）。"""
    return risk_detail(rec)["risk"]


def _load(registry_path):
    if not os.path.exists(registry_path):
        return []
    with open(registry_path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"{registry_path} 不是登记表（应为列表）")
    return data


def _save(registry_path, rows):
    tmp = registry_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    os.replace(tmp, registry_path)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate(rec):
    """返回问题列表（空＝合格）。只查格式和必填，不判风险。"""
    errs = [f"缺 {k}" for k in REQUIRED if _blank(rec.get(k))]
    if not _blank(rec.get("kind")) and rec["kind"] not in KINDS:
        errs.append(f"kind 只能是 {'/'.join(sorted(KINDS))}")
    if not _blank(rec.get("purpose")) and rec["purpose"] not in PURPOSES:
        errs.append(f"purpose 只能是 {'/'.join(sorted(PURPOSES))}")
    if str(rec.get("quote_ok", "") or "").strip() not in QUOTE_OK:
        errs.append("quote_ok 只能是「是」或空")
    bad = set(_list(rec.get("flags"))) - FLAGS
    if bad:
        errs.append(f"flags 不在词表里：{'、'.join(sorted(bad))}")
    for k in ("clip_start", "clip_end"):
        if not _blank(rec.get(k)):
            try:
                float(rec[k])
            except (TypeError, ValueError):
                errs.append(f"{k} 要写秒数")
    if not errs and float(rec["clip_end"]) < float(rec["clip_start"]):
        errs.append("clip_end 早于 clip_start")
    url = str(rec.get("source_url", ""))
    if url and not url.startswith(("http://", "https://")) and rec.get("purpose") != "自有":
        errs.append("source_url 要写原始页面链接（http 开头）；自己拍的 purpose 写「自有」、source_url 写「自有」")
    return errs


def add(registry_path, rec):
    """补齐日期、编号、指纹，校验必填，算风险档，追加写。缺必填直接报错不写（宁可登记失败，也不留半条）。"""
    rec = {k: rec.get(k, "") for k in FIELDS} | {k: v for k, v in rec.items() if k not in FIELDS}
    if _blank(rec.get("grabbed_at")):
        rec["grabbed_at"] = datetime.date.today().isoformat()
    rec["used_login"] = bool(rec.get("used_login"))
    rec["flags"] = _list(rec.get("flags"))
    rec["publish_to"] = ",".join(_list(rec.get("publish_to")))
    errs = validate(rec)
    if errs:
        raise ValueError("登记不合格：" + "；".join(errs))
    base = os.path.dirname(os.path.abspath(registry_path))
    fp = rec["file"] if os.path.isabs(rec["file"]) else os.path.join(base, rec["file"])
    if os.path.isfile(fp):
        rec["sha256"] = sha256_of(fp)
        rec["file"] = os.path.relpath(fp, base) if os.path.abspath(fp).startswith(base + os.sep) else rec["file"]
    rows = _load(registry_path)
    rec["id"] = f"S{len(rows) + 1:03d}"
    rec["risk"] = risk(rec)
    rows.append(rec)
    os.makedirs(base, exist_ok=True)
    _save(registry_path, rows)
    return rec


SETTABLE = {"purpose", "publish_to", "flags", "quote_ok", "note", "attribution", "title", "author", "license",
            "license_url", "license_checked", "commercial", "restriction"}


def update(registry_path, rid, changes):
    """学员回答风险问题后改字段（只许改 SETTABLE 里的），重新校验、重算风险档；改了什么追加进 note 留痕。"""
    bad = set(changes) - SETTABLE
    if bad:
        raise ValueError(f"这些字段不能改：{'、'.join(sorted(bad))}（risk 由规则算，不接受手填）")
    rows = _load(registry_path)
    hit = [r for r in rows if r.get("id") == rid]
    if not hit:
        raise ValueError(f"登记表里没有 {rid}")
    rec = dict(hit[-1])
    for k, v in changes.items():
        rec[k] = _list(v) if k == "flags" else (",".join(_list(v)) if k == "publish_to" else v)
    trail = f"{datetime.date.today().isoformat()} 学员答后改 " + "，".join(f"{k}={v}" for k, v in changes.items())
    rec["note"] = "；".join(x for x in (str(rec.get("note", "")).strip(), trail) if x)
    errs = validate(rec)
    if errs:
        raise ValueError("改完不合格：" + "；".join(errs))
    rec["risk"] = risk(rec)
    rows[rows.index(hit[-1])] = rec
    _save(registry_path, rows)
    return rec


def check(registry_path, files):
    """对每个文件：没登记 -> missing ["未登记"]；登记了缺必填 -> missing [字段…]；都齐 -> 不出现在结果里。
    按「相对登记表目录的路径」或文件名匹配；同名多条取最后一条（最新登记）。"""
    rows = _load(registry_path)
    base = os.path.dirname(os.path.abspath(registry_path))
    by = {}
    for r in rows:
        by[os.path.normpath(str(r.get("file", "")))] = r
        by.setdefault(os.path.basename(str(r.get("file", ""))), r)
        by[os.path.basename(str(r.get("file", "")))] = r
    out = []
    for f in files:
        fa = os.path.abspath(f)
        rel = os.path.normpath(os.path.relpath(fa, base)) if fa.startswith(base + os.sep) else None
        r = by.get(rel) if rel else None
        r = r or by.get(os.path.basename(f))
        if r is None:
            out.append({"file": f, "missing": ["未登记"]})
            continue
        miss = [k for k in REQUIRED if _blank(r.get(k))]
        if miss:
            out.append({"file": f, "missing": miss})
    return out


def credits(registry_path):
    """署名清单：每条要求或建议署名的素材一行（Pexels 要链接回 Pexels，引用公开内容要注明作者和作品名）。"""
    lines = []
    for r in _load(registry_path):
        a = str(r.get("attribution", "")).strip()
        if a:
            lines.append(f"- {a}")
    return "\n".join(lines)


def main(argv):
    if len(argv) < 2 or argv[0] not in {"check", "credits", "show", "set"}:
        print(__doc__)
        return 2
    cmd, reg = argv[0], argv[1]
    if cmd == "check":
        res = check(reg, argv[2:])
        print(json.dumps(res, ensure_ascii=False, indent=1) if res else "全部已登记、字段齐全")
        return 1 if res else 0
    if cmd == "credits":
        print(credits(reg) or "（没有需要署名的素材）")
        return 0
    if cmd == "set":
        if len(argv) < 4 or any("=" not in x for x in argv[3:]):
            print("用法：sources.py set <sources.json> S001 字段=值 [字段=值 ...]")
            return 2
        try:
            r = update(reg, argv[2], dict(x.split("=", 1) for x in argv[3:]))
        except ValueError as e:
            print(e)
            return 2
        d = risk_detail(r)
        print(json.dumps({"id": r["id"], "risk": d["risk"], "why": d["why"], "ask": d["ask"],
                          "reminders": d["reminders"]}, ensure_ascii=False, indent=1))
        return 0
    for r in _load(reg):
        d = risk_detail(r)
        print(f"{r.get('id')} [{d['risk']}] {r.get('file')} ← {r.get('platform')} {r.get('author')} "
              f"｜{r.get('license')}｜{d['why']}")
        for x in ([d["ask"]] if d["ask"] else []) + d["reminders"]:
            print(f"    · {x}")
    return 0


if __name__ == "__main__":
    import oscompat  # Windows 默认 GBK：没开 UTF-8 模式就带 -X utf8 重跑自己
    oscompat.ensure_utf8(__file__)
    sys.exit(main(sys.argv[1:]))
