#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
COT 持仓×价格 交叉模块（Tushare Pro，零依赖 urllib）

用途：取各 COT 品种「报告日(周二)收盘」与「最新收盘」，算盲区窗口涨跌幅，
供「持仓×价格交叉」使用，校正 COT 的一周滞后盲区。

Tushare 海外合约覆盖弱，用高相关国内代理：
  铜  ← 沪铜主连  CU.SHF (fut_daily)
  金  ← 沪金主连  AU.SHF (fut_daily)
  油  ← INE原油主连 SC.INE (fut_daily)
  纳指 ← 纳斯达克综合 IXIC (index_global)

用法：
  export TUSHARE_TOKEN=你的token
  python3 cot_prices.py 2026-06-09     # 指定 COT 报告日
  python3 cot_prices.py                # 默认取今天往前最近的周二
  python3 cot_prices.py --probe        # 自检：列出每个候选 ts_code 能否取到数据

注意：token 只走环境变量，绝不写进代码/页面。若某代码取不到数据，--probe 会显示，
按需在 INSTRUMENTS 里改候选代码即可。
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta


# 自动加载项目根目录 .env（零依赖）
def _load_dotenv():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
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

API = "https://api.tushare.pro"

# (标签, 接口, [候选 ts_code...])  —— 候选按顺序尝试，取第一个有数据的
INSTRUMENTS = [
    ("铜", "fut_daily", ["CU.SHF"]),
    ("金", "fut_daily", ["AU.SHF"]),
    ("油", "fut_daily", ["SC.INE"]),
    ("纳指", "index_global", ["IXIC"]),
]


def http_post(api_name, token, params, fields="trade_date,ts_code,close"):
    body = json.dumps(
        {
            "api_name": api_name,
            "token": token,
            "params": params,
            "fields": fields,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        API, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        out = json.load(resp)
    if out.get("code") != 0:
        raise RuntimeError(out.get("msg") or "Tushare 返回错误")
    d = out.get("data") or {}
    cols = d.get("fields") or []
    items = d.get("items") or []
    return [dict(zip(cols, row)) for row in items]


def close_series(api_name, ts_code, token, start, end):
    """返回 {YYYY-MM-DD: close}，按日期升序的 dict"""
    rows = http_post(
        api_name, token, {"ts_code": ts_code, "start_date": start, "end_date": end}
    )
    s = {}
    for r in rows:
        td = str(r.get("trade_date"))
        c = r.get("close")
        if td and c is not None:
            iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
            s[iso] = float(c)
    return dict(sorted(s.items()))


def latest_tuesday(today=None):
    d = today or datetime.now()
    # weekday(): Mon=0 ... Tue=1
    return (d - timedelta(days=(d.weekday() - 1) % 7)).strftime("%Y-%m-%d")


def on_or_before(series, target_iso):
    """取 <= target 的最近交易日收盘 (iso, close)"""
    keys = [k for k in series if k <= target_iso]
    if not keys:
        return None, None
    k = max(keys)
    return k, series[k]


def get_token():
    tok = os.environ.get("TUSHARE_TOKEN")
    if not tok:
        print(
            "缺少 TUSHARE_TOKEN 环境变量。\n  export TUSHARE_TOKEN=你的token",
            file=sys.stderr,
        )
        sys.exit(2)
    return tok


def fmt_date(iso):
    return iso.replace("-", "")


def probe(token):
    print("=== 自检：候选 ts_code 取数情况（近 15 天）===")
    end = datetime.now()
    start = end - timedelta(days=15)
    for label, api, codes in INSTRUMENTS:
        for code in codes:
            try:
                s = close_series(
                    api, code, token, start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
                )
                if s:
                    last = list(s.items())[-1]
                    print(
                        f"  ✅ {label:<4} {api:<12} {code:<10} "
                        f"{len(s)}条, 最新 {last[0]}={last[1]}"
                    )
                else:
                    print(f"  ⚠️ {label:<4} {api:<12} {code:<10} 0 条（换候选代码）")
            except Exception as e:
                print(f"  ❌ {label:<4} {api:<12} {code:<10} 出错: {e}")


def run(token, report_iso):
    end = datetime.now()
    start = datetime.fromisoformat(report_iso) - timedelta(days=12)
    print(f"COT 报告日: {report_iso}   今日: {end.strftime('%Y-%m-%d')}\n")
    print(
        f"{'品种':<5}{'代理代码':<10}{'报告日收盘':>12}{'最新收盘':>12}{'盲区Δ%':>10}  来源/状态"
    )
    print("-" * 64)
    for label, api, codes in INSTRUMENTS:
        done = False
        for code in codes:
            try:
                s = close_series(
                    api,
                    code,
                    token,
                    fmt_date(start.strftime("%Y-%m-%d")),
                    fmt_date(end.strftime("%Y-%m-%d")),
                )
            except Exception as e:
                print(f"{label:<5}{code:<10}{'—':>12}{'—':>12}{'—':>10}  ❌ {e}")
                done = True
                break
            if not s:
                continue
            rd, rc = on_or_before(s, report_iso)
            ld, lc = list(s.items())[-1]
            if rc is None:
                print(
                    f"{label:<5}{code:<10}{'缺报告日':>12}{lc:>12.1f}{'—':>10}  ⚠️ 报告日无数据"
                )
            else:
                delta = (lc - rc) / rc * 100
                print(
                    f"{label:<5}{code:<10}{rc:>12.1f}{lc:>12.1f}{delta:>+9.2f}%  "
                    f"Tushare代理({rd}→{ld})"
                )
            done = True
            break
        if not done:
            print(
                f"{label:<5}{codes[0]:<10}{'—':>12}{'—':>12}{'—':>10}  ⚠️ 全部候选无数据"
            )
    print("\n说明：用国内/指数代理，方向与海外同向；盲区Δ% = (最新−报告日)/报告日。")
    print("把盲区Δ% 的涨跌方向，按「持仓×价格交叉矩阵」与 ΔNet 配对即可。")


def main():
    token = get_token()
    args = [a for a in sys.argv[1:]]
    if "--probe" in args:
        probe(token)
        return
    report_iso = next((a for a in args if not a.startswith("-")), latest_tuesday())
    try:
        datetime.fromisoformat(report_iso)
    except ValueError:
        print(f"日期格式应为 YYYY-MM-DD，收到: {report_iso}", file=sys.stderr)
        sys.exit(1)
    run(token, report_iso)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        print(
            f"HTTP 错误:{e.code} {e.read().decode('utf-8', 'replace')[:200]}",
            file=sys.stderr,
        )
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"网络错误:{e.reason}", file=sys.stderr)
        sys.exit(1)
