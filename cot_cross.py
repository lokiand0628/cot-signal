#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
COT 周报 · 持仓 × 价格 交叉合成器（joiner）

把两块数据底座接到一起，自动产出「持仓×价格交叉表」：
  - COT 持仓：读本地 cot_weekly_all.csv（cot_backfill.py 产出）→ Net / ΔNet1W / 52周分位
  - 实时价格：调 cot_prices 的 Tushare 取数 → 报告日→今日「盲区窗口涨跌幅」

之前 cot_prices.py 与 backfill 隔离、只打印价格 Δ%，交叉信号还要人工把 ΔNet 和价格手工配对。
本脚本把两者 join，按 8 格交叉矩阵 + 极端分位触发规则，直接吐出可直接贴进周报的
Markdown（盲区提示 + 交叉表 + 脚注）。

用法：
  export TUSHARE_TOKEN=你的token
  python3 cot_cross.py                # 取 csv 里最新报告日
  python3 cot_cross.py 2026-06-09     # 指定 COT 报告日
  python3 cot_cross.py --no-price     # 只跑持仓口径（不联网；价格列标缺失）
  python3 cot_cross.py --self-test    # 离线自检：核对交叉矩阵 8 格 + 极端分位逻辑

口径：
  净 = 多 − 空；ΔNet = ΔLong − ΔShort（CSV 已算好）。
  52周分位 = 近 52 周内 Net ≤ 当前值的占比（rank-based，可复现）。
  价格代理：铜←CU.SHF、金←AU.SHF、油(WTI-Phys)←SC.INE、纳指←IXIC（Tushare，方向同向）。
  盲区Δ% = (最新收盘 − 报告日收盘) / 报告日收盘 × 100%。
  价格取不到 → 该品种「仅持仓·价格缺失」，结论降级为仅持仓口径，不标记运行失败。
"""

import csv
import os
import sys
from datetime import datetime, timedelta


# 自动加载项目根目录 .env（零依赖）
def _load_dotenv():
    _d = os.path.dirname(os.path.abspath(__file__))
    env_path = os.path.join(_d, ".env")
    if not os.path.exists(env_path):
        env_path = os.path.join(_d, "..", ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


_load_dotenv()

# 复用 cot_prices 的取数逻辑（与本脚本同目录），不重复造轮子
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
try:
    from cot_prices import close_series, on_or_before  # noqa: E402
except Exception:  # 价格模块缺失也不致命，退化为仅持仓口径
    close_series = None
    on_or_before = None

# 价格「滞涨/平」判定带（百分点）：|Δ%| < BAND 视为没有明确方向
BAND = 0.5

# 交叉品种：(CSV 列前缀, 价格标签, Tushare 接口, [候选 ts_code])
# 价格代理只覆盖 4 个有直接对标的品种；WTI-Fin/Brent 共享油价方向，MM-金/铜 共享金/铜价。
CROSS = [
    ("铜", "铜", "fut_daily", ["CU.SHF"]),
    ("金", "金", "fut_daily", ["AU.SHF"]),
    ("油(WTI-Phys)", "油", "fut_daily", ["SC.INE"]),
    ("纳指", "纳指", "index_global", ["IXIC"]),
]

CSV_NAME = "cot_weekly_all.csv"


# ---------- CSV / 持仓 ----------


def csv_path():
    d = os.environ.get("COT_OUTPUT_DIR", os.path.join(_HERE, "data"))
    return os.path.join(d, CSV_NAME)


def load_rows(path):
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rows.sort(key=lambda r: r["报告日"])
    return rows


def to_int(v):
    v = (v or "").strip()
    if v == "":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def pick_index(rows, target):
    """返回报告日 == target 的行下标；否则取 <= target 的最近一行；target 缺省取最新。"""
    dates = [r["报告日"] for r in rows]
    if target is None:
        return len(rows) - 1
    if target in dates:
        return dates.index(target)
    le = [i for i, d in enumerate(dates) if d <= target]
    if not le:
        raise SystemExit(f"CSV 中没有 <= {target} 的报告日（最早 {dates[0]}）")
    return le[-1]


def week_start(report_iso):
    day = datetime.fromisoformat(report_iso).date()
    return day - timedelta(days=day.weekday())


def weekly_nets(rows, column, report_iso, window=52):
    """Latest available value per calendar week as of the selected snapshot."""
    anchor = week_start(report_iso)
    first = anchor - timedelta(weeks=window - 1)
    by_week = {}
    for row in rows:
        if row["报告日"] > report_iso:
            break
        week = week_start(row["报告日"])
        if week >= first and (value := to_int(row.get(column))) is not None:
            by_week[week] = value
    return by_week


def pct_rank(net_series, current, window=52):
    """近 window 周内 Net <= current 的占比（rank-based）。返回 (分位%, 实际窗口长度)。"""
    vals = [n for n in net_series if n is not None]
    win = vals[-window:]
    if not win:
        return None, 0
    cnt = sum(1 for n in win if n <= current)
    return cnt / len(win) * 100.0, len(win)


# ---------- 价格 / 盲区 ----------


def get_token():
    return os.environ.get("TUSHARE_TOKEN")


def blind_spot(api, codes, token, report_iso):
    """取报告日收盘与最新收盘，算盲区Δ%。失败/无数据 → None。"""
    if not (token and close_series and on_or_before):
        return None
    end = datetime.now()
    start = datetime.fromisoformat(report_iso) - timedelta(days=12)
    for code in codes:
        try:
            s = close_series(
                api, code, token, start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
            )
        except Exception:
            continue
        if not s:
            continue
        rd, rc = on_or_before(s, report_iso)
        ld, lc = list(s.items())[-1]
        if rc is None or lc is None or rc == 0:
            continue
        return {
            "code": code,
            "rd": rd,
            "rc": rc,
            "ld": ld,
            "lc": lc,
            "delta": (lc - rc) / rc * 100.0,
        }
    return None


# ---------- 交叉矩阵 ----------


def price_word(delta):
    if delta is None:
        return "—"
    if delta > BAND:
        return "涨"
    if delta < -BAND:
        return "跌"
    return "滞涨/平"


def cross_signal(net, dnet, delta):
    """持仓×价格 8 格矩阵。返回 (信号, 含义)。"""
    if net is None:
        return "持仓缺失", "本期没有该品种持仓数据"
    if delta is None:
        return "仅持仓·价格缺失", "盲区未校正，结论降级为仅持仓口径"
    if dnet is None:
        return "缺ΔNet", "没有上周持仓可比较"
    up = delta > BAND
    down = delta < -BAND
    if net >= 0:  # 净多
        if dnet > 0:  # 净多增
            return (
                ("✅ 趋势确认", "顺势健康，留意分位")
                if up
                else ("⚠️ 顶背离/派发", "增仓被埋或诱多，警惕")
            )
        else:  # 净多减（含 dnet==0）
            return (
                ("🔴 多头撤退确认", "偏空")
                if down
                else ("🟡 获利了结/空头回补", "买盘仍在，别误读为转空")
            )
    else:  # 净空
        if dnet < 0:  # 净空增（净持仓更负）
            if down:
                return "🔴 空头趋势确认", "顺势偏空"
            if up:
                return "⚠️ 轧空风险", "空头被埋"
            return "⚠️ 空头增仓·价滞", "空头被埋风险，留意"
        else:  # 净空减（含 dnet==0）
            if up:
                return "🟡 空头回补反弹", "修复，未必转多"
            if down:
                return "🔴 空头趋势延续", "偏空"
            return "🟡 空头回补·价平", "修复未确认"


def extreme_trigger(pct, delta):
    """极端分位（>90% / <10%）是否被价格触发兑现。"""
    if pct is None:
        return "—"
    extreme_hi = pct > 90
    extreme_lo = pct < 10
    if not (extreme_hi or extreme_lo):
        return "—"
    if delta is None:
        return "极高分位·价缺失" if extreme_hi else "极低分位·价缺失"
    up = delta > BAND
    down = delta < -BAND
    if extreme_hi:
        # 价仍涨 → 趋势延续；滞涨/转跌 → 拥挤开始兑现
        return "极高·趋势延续(未兑现)" if up else "极高·拥挤兑现⚠️"
    # extreme_lo：价企稳反弹 → 超卖修复
    if up:
        return "极低·超卖修复"
    return "极低·延续" if down else "极低·待企稳"


# ---------- 渲染 ----------


def fmt_net(n):
    return "—" if n is None else f"{n:,}"


def net_dir(net):
    return "净多" if net >= 0 else "净空"


def dnet_dir(dnet):
    if dnet is None:
        return "—"
    if dnet > 0:
        return f"{dnet:+,}（增）"
    if dnet < 0:
        return f"{dnet:+,}（减）"
    return "0（平）"


def fmt_pct(pct, n):
    if pct is None:
        return "—"
    tag = "" if n >= 52 else f"(n={n})"
    return f"{pct:.0f}%{tag}"


def fmt_delta(delta):
    return "—" if delta is None else f"{delta:+.2f}%"


def render(report_iso, today_iso, results, token):
    out = []
    any_price = any(r["delta"] is not None for r in results)
    out.append(f"## 🆕 持仓 × 价格 交叉（报告日 {report_iso} → 今日 {today_iso}）\n")

    # 0）盲区提示
    if any_price:
        moves = [
            f"{r['prefix']} {r['delta']:+.1f}%"
            for r in results
            if r["delta"] is not None
        ]
        out.append(
            f"> **盲区提示**：本期持仓截至 **{report_iso}**，此后到 **{today_iso}** "
            f"代理价格变动：{'，'.join(moves)}。盲区内若价格剧烈反向，相关结论需打折。\n"
        )
    else:
        out.append(
            f"> **盲区提示**：本期持仓截至 **{report_iso}**。"
            f"本次未取到价格（未设 TUSHARE_TOKEN 或取数失败），交叉层降级为**仅持仓口径，盲区未校正**。\n"
        )

    # 3）交叉表
    out.append(
        "| 品种 | Net(方向) | ΔNet 1W | 52w分位 | 盲区Δ% | 价格 | 交叉信号 | 极端分位触发 |"
    )
    out.append("|---|---|---|---|---|---|---|---|")
    for r in results:
        sig, _meaning = r["signal"]
        net = r["net"]
        net_cell = "—" if net is None else f"{net_dir(net)} {fmt_net(net)}"
        out.append(
            f"| {r['prefix']} | {net_cell} | "
            f"{dnet_dir(r['dnet'])} | {fmt_pct(r['pct'], r['n'])} | "
            f"{fmt_delta(r['delta'])} | {price_word(r['delta'])} | "
            f"{sig} | {r['trigger']} |"
        )
    out.append("")

    # 脚注：数据来源标注
    srcs = []
    for r in results:
        if r["price"]:
            p = r["price"]
            srcs.append(f"{r['prefix']}←{p['code']}({p['rd']}→{p['ld']})")
        else:
            srcs.append(f"{r['prefix']}←价格缺失")
    out.append("> 脚注：")
    out.append(
        "> - 价格为 Tushare 国内/指数**代理**，与海外同向；盲区Δ% =(最新−报告日)/报告日。"
    )
    out.append(f"> - 价格来源：{'；'.join(srcs)}。")
    out.append("> - ΔNet 1W = 本期净持仓减去上个自然周最后一期有效净持仓；缺上周数据则留空。")
    out.append(
        "> - 52周分位 = 含本周的最近 52 个自然周，每周取截至本期的最后一份有效快照；"
        "分位为 Net ≤ 当前值的占比。"
    )
    out.append(
        "> - 交叉信号 = 持仓×价格矩阵；极端分位(>90%/<10%)是否兑现取决于价格方向。"
    )
    if not token:
        out.append(
            "> - ⚠️ 未设 TUSHARE_TOKEN，价格层未运行；`export TUSHARE_TOKEN=…` 后重跑可补全。"
        )
    out.append("\n*仅作信息与研究参考，不构成投资建议。*")
    return "\n".join(out)


# ---------- 主流程 ----------


def build(report_arg, use_price):
    path = csv_path()
    if not os.path.exists(path):
        raise SystemExit(f"找不到 {path}；先跑 cot_backfill.py 生成。")
    rows = load_rows(path)
    idx = pick_index(rows, report_arg)
    row = rows[idx]
    report_iso = row["报告日"]
    today_iso = datetime.now().strftime("%Y-%m-%d")
    token = get_token() if use_price else None

    results = []
    for prefix, plabel, api, codes in CROSS:
        net = to_int(row.get(f"{prefix}-净"))
        snapshots = weekly_nets(rows, f"{prefix}-净", report_iso)
        previous = snapshots.get(week_start(report_iso) - timedelta(weeks=1))
        dnet = net - previous if net is not None and previous is not None else None
        pct, n = pct_rank(list(snapshots.values()), net) if net is not None else (None, 0)
        price = blind_spot(api, codes, token, report_iso) if use_price else None
        delta = price["delta"] if price else None
        results.append(
            {
                "prefix": prefix,
                "net": net,
                "dnet": dnet,
                "pct": pct,
                "n": n,
                "price": price,
                "delta": delta,
                "signal": cross_signal(net, dnet, delta),
                "trigger": extreme_trigger(pct, delta),
            }
        )
    return render(report_iso, today_iso, results, token)


# ---------- 自检 ----------


def self_test():
    print("=== 交叉矩阵自检（8 格 + 边界）===")
    cases = [
        # (net, dnet, delta, 预期信号关键词)
        ("净多增·涨", 100, 50, 2.0, "趋势确认"),
        ("净多增·跌", 100, 50, -2.0, "顶背离"),
        ("净多增·滞涨", 100, 50, 0.1, "顶背离"),
        ("净多减·涨", 100, -50, 2.0, "获利了结"),
        ("净多减·跌", 100, -50, -2.0, "多头撤退"),
        ("净空增·跌", -100, -50, -2.0, "空头趋势确认"),
        ("净空增·涨", -100, -50, 2.0, "轧空"),
        ("净空减·涨", -100, 50, 2.0, "空头回补反弹"),
        ("净空减·跌", -100, 50, -2.0, "空头趋势延续"),
        ("价格缺失", 100, 50, None, "价格缺失"),
    ]
    ok = True
    for name, net, dnet, delta, kw in cases:
        sig, _ = cross_signal(net, dnet, delta)
        good = kw in sig
        ok = ok and good
        print(f"  [{'✅' if good else '❌'}] {name:<10} → {sig}")
    print("\n=== 极端分位触发自检 ===")
    trig_cases = [
        ("极高+涨", 95, 2.0, "趋势延续"),
        ("极高+跌", 95, -2.0, "拥挤兑现"),
        ("极高+滞涨", 95, 0.1, "拥挤兑现"),
        ("极低+涨", 5, 2.0, "超卖修复"),
        ("极低+跌", 5, -2.0, "延续"),
        ("中性", 50, 2.0, "—"),
        ("极高+价缺", 95, None, "价缺失"),
    ]
    for name, pct, delta, kw in trig_cases:
        t = extreme_trigger(pct, delta)
        good = kw in t
        ok = ok and good
        print(f"  [{'✅' if good else '❌'}] {name:<10} → {t}")
    print(f"\n自检结果：{'全部通过 ✅' if ok else '有失败 ❌'}")
    return 0 if ok else 1


def main():
    args = sys.argv[1:]
    if "--self-test" in args:
        sys.exit(self_test())
    use_price = "--no-price" not in args
    report_arg = next((a for a in args if not a.startswith("-")), None)
    if report_arg:
        try:
            datetime.fromisoformat(report_arg)
        except ValueError:
            raise SystemExit(f"日期格式应为 YYYY-MM-DD，收到: {report_arg}")
    print(build(report_arg, use_price))


if __name__ == "__main__":
    main()
