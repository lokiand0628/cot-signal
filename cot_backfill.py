#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CFTC COT 全量历史数据拉取（Legacy + Disaggregated 两套数据集）

两套数据集：
  - Legacy COT Combined      (dataset jun7-fc8e)  → Non-Commercial（广义投机）
  - Disaggregated COT Combined (dataset kh3c-gbw2) → Managed Money（基金/CTA，仅金、铜）

品种与列：
  铜 / 金 / 油(WTI-Phys) / 油(WTI-Fin) / 纳指   → 多 · 空 · 净 · Δ净（NC 口径）
  油(Brent)                                      → 净（NC，历史多为净空，仅记净）
  MM-金 / MM-铜                                  → 净（Managed Money）

  净   = 多 − 空
  Δ净  = ΔLong − ΔShort（按上一报告期比较，直接取 CFTC change_* 字段）

输出（默认当前目录）:
  - cot_weekly_all.csv          (全量)
  - cot_YYYY_YYYY.csv           (按 5 年分段)
"""
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

# === 配置 ===
# START_DATE 设为 None 则各品种自动从其最早可用数据开始（不同数据集起点不同）
START_DATE = None
END_DATE = datetime.now().strftime("%Y-%m-%d")
# 默认输出到本脚本所在目录；可用环境变量 COT_OUTPUT_DIR 覆盖
OUTPUT_DIR = os.environ.get(
    "COT_OUTPUT_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
)

DATASETS = {
    "legacy": "https://publicreporting.cftc.gov/resource/jun7-fc8e.json",
    "disagg": "https://publicreporting.cftc.gov/resource/kh3c-gbw2.json",
}

# 抓取目标: (dataset, where 过滤, 列前缀, 模式)
#   模式 nc4    → Non-Commercial 多/空/净/Δ净
#   模式 nc_net → Non-Commercial 仅净（Brent）
#   模式 mm_net → Managed Money 仅净（金、铜）
TARGETS = [
    ("legacy", "contract_market_name='COPPER- #1'",              "铜",           "nc4"),
    ("legacy", "contract_market_name='GOLD'",                    "金",           "nc4"),
    ("legacy", "contract_market_name='WTI-PHYSICAL'",            "油(WTI-Phys)", "nc4"),
    ("legacy", "contract_market_name='WTI FINANCIAL CRUDE OIL'", "油(WTI-Fin)",  "nc4"),
    ("legacy", "contract_market_name='NASDAQ-100 Consolidated'", "纳指",         "nc4"),
    ("legacy", "contract_market_name='BRENT LAST DAY'",          "油(Brent)",    "nc_net"),
    ("disagg", "contract_market_name='GOLD'",                    "MM-金",        "mm_net"),
    ("disagg", "contract_market_name='COPPER- #1'",              "MM-铜",        "mm_net"),
]

# CSV 列布局（固定顺序，便于长期追加）: (前缀, [列名])
COLUMNS = [
    ("铜",           ["多", "空", "净", "Δ净"]),
    ("金",           ["多", "空", "净", "Δ净"]),
    ("油(WTI-Phys)", ["多", "空", "净", "Δ净"]),
    ("油(WTI-Fin)",  ["多", "空", "净", "Δ净"]),
    ("纳指",         ["多", "空", "净", "Δ净"]),
    ("油(Brent)",    ["净"]),
    ("MM-金",        ["净"]),
    ("MM-铜",        ["净"]),
]

# 各模式需要的字段
FIELDS = {
    "nc": ("report_date_as_yyyy_mm_dd,contract_market_name,"
           "noncomm_positions_long_all,noncomm_positions_short_all,"
           "change_in_noncomm_long_all,change_in_noncomm_short_all"),
    "mm": ("report_date_as_yyyy_mm_dd,contract_market_name,"
           "m_money_positions_long_all,m_money_positions_short_all,"
           "change_in_m_money_long_all,change_in_m_money_short_all"),
}

HEADERS = {}


def quarter_label(date_str: str) -> str:
    d = datetime.fromisoformat(date_str.split("T")[0])
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def header_row():
    row = ["季度", "报告日"]
    for prefix, keys in COLUMNS:
        for key in keys:
            row.append(f"{prefix}-{key}")
    return row


def fetch_one(dataset: str, where_clause: str, select_fields: str,
              start_date, end_date: str):
    """拉取单个品种全量数据（自动翻页）"""
    base = DATASETS[dataset]
    out, offset, page = [], 0, 1000
    date_filter = (
        f" AND report_date_as_yyyy_mm_dd <= '{end_date}T00:00:00.000'"
    )
    if start_date:
        date_filter = (
            f" AND report_date_as_yyyy_mm_dd >= '{start_date}T00:00:00.000'"
            + date_filter
        )
    while True:
        params = {
            "$select": select_fields,
            "$where": f"({where_clause}){date_filter}",
            "$order": "report_date_as_yyyy_mm_dd ASC",
            "$limit": str(page),
            "$offset": str(offset),
        }
        url = base + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=60) as resp:
            batch = json.load(resp)
        if not batch:
            break
        out.extend(batch)
        if len(batch) < page:
            break
        offset += page
        time.sleep(0.2)
    return out


def extract(row, mode):
    """按模式从单条记录抽出 {列名: 值}"""
    if mode in ("nc4", "nc_net"):
        long_ = int(row["noncomm_positions_long_all"])
        short = int(row["noncomm_positions_short_all"])
        net = long_ - short
        if mode == "nc_net":
            return {"净": net}
        dlong = int(row.get("change_in_noncomm_long_all") or 0)
        dshort = int(row.get("change_in_noncomm_short_all") or 0)
        return {"多": long_, "空": short, "净": net, "Δ净": dlong - dshort}
    if mode == "mm_net":
        long_ = int(row["m_money_positions_long_all"])
        short = int(row["m_money_positions_short_all"])
        return {"净": long_ - short}
    raise ValueError(f"未知模式: {mode}")


def cell(rows_by_date, d, prefix, key):
    v = rows_by_date.get(d, {}).get(prefix, {}).get(key)
    return "" if v is None else v


def write_csv(filepath, dates, rows_by_date):
    with open(filepath, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header_row())
        for d in dates:
            row = [quarter_label(d), d]
            for prefix, keys in COLUMNS:
                for key in keys:
                    row.append(cell(rows_by_date, d, prefix, key))
            w.writerow(row)
    print(f"  → {filepath} ({len(dates)} 期)", flush=True)


def generate_split_files(rows_by_date, years_per_file: int = 5):
    if not rows_by_date:
        return
    sorted_dates = sorted(rows_by_date.keys())
    min_year = datetime.fromisoformat(sorted_dates[0]).year
    max_year = datetime.fromisoformat(sorted_dates[-1]).year

    start_year = min_year
    while start_year <= max_year:
        end_year = min(start_year + years_per_file - 1, max_year)
        dates_in_range = [
            d for d in sorted_dates
            if start_year <= datetime.fromisoformat(d).year <= end_year
        ]
        if dates_in_range:
            filepath = os.path.join(OUTPUT_DIR, f"cot_{start_year}_{end_year}.csv")
            write_csv(filepath, dates_in_range, rows_by_date)
        start_year = end_year + 1


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    print(f"拉取范围: {START_DATE or '最早'} ~ {END_DATE}")
    print(f"输出目录: {OUTPUT_DIR}\n", flush=True)

    rows_by_date = {}
    for dataset, where, prefix, mode in TARGETS:
        sel = FIELDS["mm" if mode == "mm_net" else "nc"]
        print(f"拉取 {prefix} ({dataset}) ...", flush=True)
        data = fetch_one(dataset, where, sel, START_DATE, END_DATE)
        print(f"  得 {len(data)} 条", flush=True)
        for row in data:
            date = row["report_date_as_yyyy_mm_dd"].split("T")[0]
            rows_by_date.setdefault(date, {})[prefix] = extract(row, mode)

    # 全量文件
    all_file = os.path.join(OUTPUT_DIR, "cot_weekly_all.csv")
    write_csv(all_file, sorted(rows_by_date.keys()), rows_by_date)
    print(f"\n完成全量(共 {len(rows_by_date)} 期)", flush=True)

    # 分段文件
    print("\n生成分段 CSV...", flush=True)
    generate_split_files(rows_by_date, years_per_file=5)
    print("\n全部完成!", flush=True)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:200]
        print(f"HTTP 错误:{e.code} {body}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"网络错误:{e.reason}", file=sys.stderr)
        sys.exit(1)
