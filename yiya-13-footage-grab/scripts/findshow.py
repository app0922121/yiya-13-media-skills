#!/usr/bin/env python3
"""节目名 → 候选节目，或按关键词在整份 RSS 里找某一期（grab.py resolve 调这里）。

  grab.py resolve "节目名"                         # 列候选节目（Apple 播客目录＋YouTube），去重
  grab.py resolve "节目名" --episode "Zoom 安全"    # 同名节目的 RSS 全部期数＋YouTube 里按标题和简介搜
  grab.py resolve --feed <RSS> [--episode 关键词]   # 只搜这一档；不给关键词就列最近 10 期

结论（stdout 的 JSON 里 status）只按固定规则定，规则写在 decide() 注释里：
  one ＝ 只有一家、且恰好一期对上全部关键词 → 可以照 fetch 命令抓，交付时说清是哪一期；
  ask ＝ 同名不同家，或没有一期能对上全部关键词，或对上的不止一期 → 必须停下把候选给学员挑（退出码 8）。
⚪ 借 Subcast resolver「同名多个就列出来问人」的思路（AGPL，只借思路、代码自写）。
"""
import html as htmllib
import json
import re
import urllib.parse

ASK = 8  # 退出码：要学员挑


def norm(s):
    """比较用：小写，去掉空白和标点，只留字母数字和汉字。"""
    return re.sub(r"[^0-9a-z一-鿿]+", "", htmllib.unescape(s or "").lower())


def strip_tags(s):
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s or "", flags=re.S)
    s = htmllib.unescape(s)  # 有的 RSS 把 HTML 转义后放进简介，先还原再去标签
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _tag(block, name):
    m = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", block, re.S)
    return strip_tags(m.group(1)) if m else ""


def parse_feed(xml):
    """RSS → {show, author, items:[{title, date, page, audio, desc}]}，items 保持 RSS 里的顺序（通常新的在前）。"""
    head = re.split(r"<item\b", xml, maxsplit=1)[0]
    items = []
    for it in re.findall(r"<item\b[^>]*>(.*?)</item>", xml, re.S):
        enc = re.search(r'<enclosure\b[^>]*\burl="([^"]+)"', it)
        desc = " ".join(x for x in (_tag(it, "description"), _tag(it, "itunes:summary"),
                                    _tag(it, "content:encoded")) if x)
        items.append({"title": _tag(it, "title"), "date": _tag(it, "pubDate"), "page": _tag(it, "link"),
                      "audio": htmllib.unescape(enc.group(1)) if enc else "", "desc": desc})
    return {"show": _tag(head, "title"), "author": _tag(head, "itunes:author"), "items": items}


def keywords(q):
    return [k for k in re.split(r"[\s,，、]+", (q or "").strip()) if k]


def match(text, kws):
    t = (text or "").lower()
    return [k for k in kws if k.lower() in t]


def fetch_cmd(ep, show, feed):
    return (f'python3 -I grab.py fetch "{ep.get("audio", "")}" --audio-only --section <起-止> '
            f'--source-page "{ep.get("page") or feed}" --title "{ep.get("title", "")}" --author "{show}"')


def search_feed(feed_url, data, kws, limit=10):
    """在一档节目的全部期数里搜：对上全部关键词的算 full，对上一部分的算 partial（只供学员认，不当结论）。
    返回 (full 前 limit 条, partial 前 limit 条, full 总数, 每个词对上的期数)。"""
    full, part, freq = [], [], {k: 0 for k in kws}
    for ep in data["items"]:
        for k in match(ep["title"] + " " + ep["desc"], kws):
            freq[k] += 1
    for ep in data["items"]:
        hit = match(ep["title"] + " " + ep["desc"], kws)
        if not hit:
            continue
        row = {"show": data["show"], "title": ep["title"], "date": ep["date"], "page": ep["page"],
               "matched": hit, "snippet": _snippet(ep["title"] + " " + ep["desc"], hit),
               "fetch": fetch_cmd(ep, data["author"] or data["show"], feed_url)}
        (full if len(hit) == len(kws) else part).append(row)
    # 只对上一部分的：越少见的词对上越靠前（「Zoom」只出现 2 期，比出现上百期的「安全」更有用）
    part.sort(key=lambda r: -sum(1 / freq[k] for k in r["matched"]))
    return full[:limit], part[:limit], len(full), freq


def _snippet(text, hit, width=40):
    i = text.lower().find(hit[0].lower())
    return text[max(0, i - width): i + width] if i >= 0 else text[:width * 2]


def dedupe(rows, key):
    seen, out = set(), []
    for r in rows:
        k = key(r)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def podcast_key(r):
    return r.get("feed") or (norm(r.get("title")), norm(r.get("author")))


def decide(name, kws, shows, yt_named, full_hits):
    """固定规则（不另下判断）：
    D1 家＝同名候选按「来源＋作者/频道」分组：Apple 播客按 (title, author)，YouTube 按频道名；
       只算名字里含节目名的（去空格标点后比）。
    D2 有 ≥2 家 → ask（同名不同家，不知道学员说的是哪一家）。
    D3 给了关键词：全部关键词都对上的期数 ≠ 1 → ask（0 期＝没对上；≥2 期＝不知道是哪一期）。
    D4 一家都没有 → none（退出码 3）。其余 → one。"""
    fams = {("播客", norm(s["title"]), norm(s["author"])) for s in shows}
    fams |= {("YouTube", norm(v["author"])) for v in yt_named}
    reasons = []
    if not fams:
        return "none", ["没有名字里含「%s」的节目或频道" % name]
    if len(fams) >= 2:
        reasons.append(f"同名不同家：有 {len(fams)} 家名字里含「{name}」，不能确定学员说的是哪一家")
    if kws and full_hits != 1:
        reasons.append("没有一期能对上全部关键词「%s」" % " ".join(kws) if full_hits == 0
                       else f"对上全部关键词的有 {full_hits} 期，不能确定是哪一期")
    return ("ask" if reasons else "one"), reasons


def resolve(args, http_get, ytsearch, check_url, log):
    """返回退出码；结果 JSON 打到 stdout。http_get(url)->str；ytsearch(query, n)->[entry]。"""
    kws = keywords(getattr(args, "episode", None))
    if args.feed:
        check_url(args.feed)
        data = parse_feed(http_get(args.feed))
        if not kws:
            out = {"show": data["show"], "total": len(data["items"]),
                   "latest": [{"title": e["title"], "date": e["date"], "page": e["page"],
                               "fetch": fetch_cmd(e, data["author"] or data["show"], args.feed)}
                              for e in data["items"][:10]]}
            print(json.dumps(out, ensure_ascii=False, indent=1))
            return 0
        full, part, n, freq = search_feed(args.feed, data, kws)
        status = "one" if n == 1 else "ask"
        out = {"status": status, "show": data["show"], "searched": len(data["items"]), "keywords": kws,
               "hits_per_keyword": freq, "full": full, "partial": part,
               "reasons": [] if n == 1 else [("没有一期能对上全部关键词" if n == 0 else f"对上的有 {n} 期")]}
        print(json.dumps(out, ensure_ascii=False, indent=1))
        if status == "ask":
            log("没有一期能明确对上：把候选（含只对上部分关键词的）给学员挑，或请他发单集链接，不要猜。")
        return 0 if status == "one" else ASK

    name = args.name.strip()
    shows, others, notes = [], [], []
    try:
        q = urllib.parse.urlencode({"media": "podcast", "term": name, "limit": 10})
        for r in json.loads(http_get(f"https://itunes.apple.com/search?{q}")).get("results", []):
            row = {"source": "Apple 播客目录", "title": r.get("collectionName") or "", "author": r.get("artistName") or "",
                   "episodes": r.get("trackCount"), "feed": r.get("feedUrl") or "",
                   "next": f'python3 -I grab.py resolve --feed "{r.get("feedUrl")}"'}
            (shows if norm(name) in norm(row["title"]) else others).append(row)
    except Exception as e:  # noqa: BLE001 目录查不到不影响 YouTube 这一路
        notes.append(f"Apple 播客目录查询失败：{e}")
    shows, others = dedupe(shows, podcast_key), dedupe(others, podcast_key)
    yt_all = []
    try:
        for e in ytsearch(" ".join([name] + kws), 8 if kws else 5):
            yt_all.append({"source": "YouTube", "title": e.get("title") or "", "author": e.get("channel") or
                           e.get("uploader") or "", "duration": e.get("duration"), "url": e.get("url") or "",
                           "desc": e.get("description") or ""})
    except Exception as e:  # noqa: BLE001
        notes.append(f"YouTube 搜索失败：{e}")
    yt_all = dedupe(yt_all, lambda r: r["url"] or (norm(r["title"]), norm(r["author"])))
    yt_named = [v for v in yt_all if norm(name) in norm(v["author"])
                or ("【" + name + "】") in v["title"] or ("[" + name + "]") in v["title"]]

    full, part, full_n = [], [], 0
    if kws:
        for s in shows[:3]:  # 只搜名字对得上的前 3 家，每家整份 RSS
            if not s["feed"]:
                continue
            try:
                check_url(s["feed"])
                data = parse_feed(http_get(s["feed"]))
            except Exception as e:  # noqa: BLE001
                notes.append(f"{s['title']} 的 RSS 读不到：{e}")
                continue
            s["searched"] = len(data["items"])
            f, p, n, s["hits_per_keyword"] = search_feed(s["feed"], data, kws)
            full += f
            part += p
            full_n += n
        for v in yt_named:
            hit = match(v["title"] + " " + v["desc"], kws)
            if hit:
                row = {"show": f"YouTube 频道「{v['author']}」", "title": v["title"], "page": v["url"],
                       "matched": hit, "fetch": f'python3 -I grab.py fetch "{v["url"]}" --section <起-止>'}
                if len(hit) == len(kws):
                    full.append(row)
                    full_n += 1
                else:
                    part.append(row)
    status, reasons = decide(name, kws, shows, yt_named, full_n)
    out = {"status": status, "name": name, "keywords": kws, "reasons": reasons,
           "shows": shows + [dict(v, kind="同名 YouTube 频道") for v in yt_named],
           "full": full, "partial": part[:10], "others": others + [v for v in yt_all if v not in yt_named],
           "notes": notes}
    for v in out["shows"] + out["others"]:
        v.pop("desc", None)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if status == "ask":
        log("必须停下：把 shows（各家）和 full/partial（各期）给学员挑，或请他发单集链接。不要替他猜。")
    return {"one": 0, "ask": ASK, "none": 3}[status]
