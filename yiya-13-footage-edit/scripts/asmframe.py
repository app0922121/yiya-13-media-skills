#!/usr/bin/env python3
"""路线 B 画面层的滤镜和取景（planck.py 到了 758 行，1.2.1 拆出）：口播原字幕的抠字（sub_mask / sub_key）、
换景别放大前擦字（unsub）、换景别裁框（zoom_crop / zoom_frame / zoom_path）。不碰 ffmpeg 进程，只拼滤镜字符串和算数，
测试直接调。planck.py 把这些名字原样转出，老代码 planck.xxx 照用。"""

ZOOM_MIN, ZOOM_MAX = 1.15, 2.0                    # 换景别：1.08 倍成片里看不出来（评测 12-04），至少 1.15
SUB_LUMA, SUB_CHROMA = 190, 28  # 抠原字幕：亮度 >190 且接近白色（色度偏离 <28）的像素算字（白字）
SUB_SAT, SUB_SAT_LUMA = 70, 60  # 或者颜色很艳（两路色度偏离之和 >70）且不太暗（亮度 >60）：红字、黄字（solo 截段的红字实测）


def zoom_crop(W, H, scale, band=None, keep=None, need=None, prefer="face"):
    """换景别从口播画面裁哪一块（x, y, 宽, 高），再放大回 W×H。没有字幕带：以画面中心放大。
    有字幕带：以字幕带上沿为不动点放大（裁框上沿 y = band − band/scale）——字幕带以上的东西放大后还在字幕带以上，
    不会被推到新字幕底下（第三轮盲评：黄纸最下一行红字被字幕压住）。裁框因此会带进原字幕那几行，所以放大前先把原字幕
    擦掉（unsub），放大后再叠回原字幕（sub_key）。
    keep＝这段里本人人脸框上沿的最高处（0–1）：裁框上沿不低于它（不切脸）。need＝裁框上沿至少要到第几行（像素），
    画面里大字的最下一行才不被推到新字幕底下（zoom_need）。两者冲突时 prefer="face" 护脸、"text" 护字。"""
    cw, ch = W / scale, H / scale
    x = (W - cw) / 2
    if band:
        y = band - band / scale
        face = keep * H if keep is not None else None
        if face is not None:
            y = min(y, face)
        if need is not None and y < need and (face is None or need <= face or prefer == "text"):
            y = need
        y = min(max(0.0, y), H - ch)
    else:
        y = (H - ch) / 2
    ev = lambda v: int(v) - int(v) % 2  # noqa: E731
    return ev(x), ev(y), ev(cw), ev(ch)


def span_tags(tags, at, dur, key, pick):
    """[at, at+dur]（前后各多看 0.5 秒）取样帧里某一项（keep / text_bottom）的最小或最大值；没有取样或旧数据返回 None。"""
    vs = [x[key] for x in tags or [] if at - 0.5 <= x["t"] <= at + dur + 0.5 and x.get(key) is not None]
    return pick(vs) if vs else None


ZOOM_SLEW = 40.0   # 换景别裁框跟着人上下移的最快速度（原片像素/秒，1.25 倍时成片约 50 像素/秒）：慢慢摇，不跳
ZOOM_STILL = 30    # 各取样要的裁框上沿相差不到 30 像素就不摇，用一个固定裁框


def zoom_frame(W, H, scale, band, rows, tags, at, dur, prefer="face"):
    """换景别这一段的裁框。prep 每秒取样记了人脸框上沿（keep）和画面大字的最下沿（text_bottom），逐个取样算裁框上沿：
    护住人脸、字卡最下一行不被推到新字幕底下（zoom_crop），再连成一条慢慢摇的路径（人前后挪时裁框跟着走，速度
    ≤ ZOOM_SLEW）。返回 (静态裁框（剪映草稿用，取路径中位）, 提示或 None, 路径 [(相对秒, y)] 或 None＝不用摇)。
    某些取样里脸和字保不全才提示：默认护脸，计划写 frame: "text" 改护字。只提示，倍数和护哪样由模型定。"""
    base = zoom_crop(W, H, scale, band)
    if not band:
        return base, None, None
    limit = band + max(0, rows[0] if rows else 0)
    samp = sorted((x for x in tags or [] if at - 1.0 <= x["t"] <= at + dur + 1.0), key=lambda x: x["t"])
    pts, clash, cover, cut = [], [], 0, 0
    for x in samp:
        keep, tb = x.get("keep"), x.get("text_bottom")
        need = tb * H - limit / scale if tb else None
        y = zoom_crop(W, H, scale, band, keep, need, prefer)[1]
        pts.append((round(x["t"] - at, 3), y))
        if need is not None and keep is not None and need > keep * H + 2 and at - 0.5 <= x["t"] <= at + dur + 0.5:
            clash.append(x["t"])
            cover = max(cover, int((need - y) * scale)) if y < need else cover
            cut = max(cut, int(y - keep * H)) if y > keep * H else cut
    if pts:  # 摇的路径：护字时往下的目标提前摇到，护脸时往上的目标提前摇到（包络），速度不超过 ZOOM_SLEW
        pick, sgn = (max, -1) if prefer == "text" else (min, 1)
        pts = [(t, pick(yj + sgn * ZOOM_SLEW * abs(t - tj) for tj, yj in pts)) for t, _ in pts]
        top = H - base[3]
        pts = [(t, int(min(max(0.0, y), top)) // 2 * 2) for t, y in pts]
    ys = [y for _, y in pts]
    # 只有一个固定裁框护不全（整段里最高的脸和最低的字冲突）才摇；人脸检测抖动差不到 ZOOM_STILL 也不摇
    keep_all, tb_all = span_tags(tags, at, dur, "keep", min), span_tags(tags, at, dur, "text_bottom", max)
    need_all = tb_all * H - limit / scale if tb_all else None
    fixed = zoom_crop(W, H, scale, band, keep_all, need_all, prefer)[1]
    torn = keep_all is not None and need_all is not None and need_all > keep_all * H + 2
    path = pts if torn and ys and max(ys) - min(ys) > ZOOM_STILL else None
    crop = (base[0], sorted(ys)[len(ys) // 2] if path else fixed, base[2], base[3])
    msg = None
    if clash:
        msg = (f"放大 {scale} 倍时 {clash[0]:.0f}–{clash[-1]:.0f} 秒脸和字卡最下一行保不全：" +
               (f"按 frame: text 护字，额头最多切掉约 {cut} 像素" if prefer == "text" else
                f"现在护脸，字卡最下一行最多被字幕压住约 {cover} 像素；要字就在这段写 frame: \"text\"（会切到一点额头），"
                "或者把倍数降一点，或者不在这里换景别"))
    return crop, msg, path


def zoom_y_expr(path, fps):
    """摇的路径 → ffmpeg crop 的 y 表达式（按帧号算秒，段间直线插值；整段用单引号包起来，逗号不用转义）。"""
    (t0, y0) = path[-1]
    expr = f"{y0}"
    for (ta, ya), (tb, yb) in reversed(list(zip(path, path[1:]))):
        expr = f"if(lt(n/{fps},{tb}),{ya}+({yb - ya})*clip((n/{fps}-{ta})/{max(tb - ta, 0.001):.3f},0,1),{expr})"
    return f"'{expr}'"


KEY_PAD = 24  # 抠字、擦字时字幕带往上多取的行数（只用来认「大块」，不抠字）。12-04 第三轮盲评：黄纸下沿斜伸进字幕带，被字幕行
              # 一截截成了细楔子，躲过「去大块」被当成字叠回去——成片 63–65 秒字幕左上方那一笔、红字上那条带就是它。


def sub_mask(w, bh, rows=None, pad=0, lab="m"):
    """原字幕笔画蒙版的滤镜链。输入：yuv444p 的 w×(pad+bh)，上面 pad 行是字幕带上方的原片（只用来认大块），下面 bh 行
    是字幕带；输出 gray w×bh：字＝255。亮且近白（白字），或颜色很艳又不太暗（红字、黄字）的像素，限字幕行 rows（相对
    字幕带上沿），再减掉「开运算」留下的大块（腐蚀 k 次再膨胀回来还在的，是白衬衫、亮墙、黄纸这类背景，不是细笔画）。
    大块在没截行之前认：从字幕带上方伸进来的东西（举着的纸、衣服）是整块，不会被字幕行截成细条混进字里。
    lab：滤镜标签前缀（同一条滤镜链里用两次时不重名）。"""
    r0, r1 = rows if rows and rows[1] > 0 else (0, bh)
    du, dv = "abs(cb(X,Y)-128)", "abs(cr(X,Y)-128)"
    core = (f"gt(gt(lum(X,Y),{SUB_LUMA})*lt({du},{SUB_CHROMA})*lt({dv},{SUB_CHROMA})"
            f"+gt(lum(X,Y),{SUB_SAT_LUMA})*gt({du}+{dv},{SUB_SAT}),0)")
    lo, hi = pad + max(0, r0), pad + min(bh, r1)
    k = max(4, round(w / 320))  # 1280 宽：笔画 ≤8 像素算字
    return (f"geq=lum='255*{core}':cb=128:cr=128,format=gray,split[{lab}a][{lab}b];"
            f"[{lab}a]geq=lum='lum(X,Y)*between(Y,{lo},{hi})'[{lab}row];[{lab}b]{'erosion,' * k}{'dilation,' * (k + 2)}"
            f"null[{lab}big];[{lab}row][{lab}big]blend=all_mode=subtract,crop={w}:{bh}:0:{pad}")  # 大块再外扩 2 像素


def sub_key(w, bh, rows=None, pad=0, lab="k"):
    """抠原片字幕的滤镜（输入：口播 w×(pad+bh)，字幕带连同上方 pad 行）：sub_mask 的笔画取原片颜色，外面一圈（膨胀
    2 次＋轻微模糊）是黑描边，其余全透明——原片背景一点不带。输出 w×bh、带透明通道，叠到字幕带上。"""
    return (f"format=yuv444p,split[{lab}c][{lab}m];[{lab}m]{sub_mask(w, bh, rows, pad, lab + 'm')},split[{lab}t][{lab}h];"
            f"[{lab}h]dilation,dilation,gblur=sigma=0.8[{lab}ha];[{lab}c]crop={w}:{bh}:0:{pad},split[{lab}c1][{lab}c2];"
            f"[{lab}c1]lutyuv=y=16:u=128:v=128[{lab}kb];[{lab}kb][{lab}ha]alphamerge[{lab}ol];[{lab}c2][{lab}t]alphamerge"
            f"[{lab}tx];[{lab}ol][{lab}tx]overlay=format=auto")


UNSUB_GROW, UNSUB_SIGMA = 6, 18   # 擦字：笔画外扩 6 像素（连原字幕自带的黑边、阴影）；用周围 18 像素高斯范围的颜色补


def unsub(w, bh, rows=None, pad=0, lab="u"):
    """把原字幕擦掉（换景别放大前用；输入：口播 w×(pad+bh)，字幕带连同上方 pad 行）：sub_mask 认出的笔画外扩
    UNSUB_GROW 像素，用「只看笔画以外像素的高斯平均」补上（归一化卷积，32 位浮点算，免得 8 位除法出色块），
    边缘羽化 2 像素。补出来的是一片和周围同色的柔和底——放大后落在新字幕底下和两边。输出 w×bh（yuv420p）。"""
    return (f"format=yuv444p,split=3[{lab}s][{lab}k][{lab}n];[{lab}k]{sub_mask(w, bh, rows, pad, lab + 'm')},"
            f"pad={w}:{pad + bh}:0:{pad}:black,{'dilation,' * UNSUB_GROW}format=gbrpf32le,split[{lab}m1][{lab}m2];"
            f"[{lab}m1]negate,split[{lab}i1][{lab}i2];[{lab}n]format=gbrpf32le[{lab}nf];"
            f"[{lab}nf][{lab}i1]blend=all_mode=multiply,gblur=sigma={UNSUB_SIGMA}:steps=3[{lab}num];"
            f"[{lab}i2]gblur=sigma={UNSUB_SIGMA}:steps=3[{lab}den];"
            f"[{lab}num][{lab}den]blend=all_expr='if(gt(B,0.001),min(1,A/B),0)'[{lab}fill];"
            f"[{lab}m2]gblur=sigma=2[{lab}ms];[{lab}s]format=gbrpf32le[{lab}sf];"
            f"[{lab}sf][{lab}fill][{lab}ms]maskedmerge,crop={w}:{bh}:0:{pad},format=yuv420p")
