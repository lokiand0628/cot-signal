# cot-signal

抓取 **CFTC COT（Commitments of Traders，交易者持仓报告）** 全量历史数据，并把「持仓变化」与「价格走势」交叉对齐，直接产出可贴进周报的 Markdown 表格。

纯 Python 标准库实现，零第三方依赖。

> 附带的 `data/` 里已经放了 1995–2026 年的 COT 数据快照（截至 2026-06-23），克隆下来即可直接跑分析；重跑 `cot_backfill.py` 可补到最新一期。

## 背景

CFTC 的 COT 报告披露各类资金在期货市场的多空持仓。自 2026 年 12 月 16 日起，[通常每周发布两次](https://www.cftc.gov/PressRoom/PressReleases/9336-26)：周三发布周一持仓，周五发布周三持仓；节假日以[官方日历](https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm)为准。报告日指持仓截至日，不是发布日期。本项目做两件事：

1. 把历史数据落成稳定的 CSV，方便长期追加和做分位统计；
2. 用报告日到今天这段「盲区」的涨跌，去校正持仓信号——持仓在加多、但价格已经在跌，和持仓在加多、价格同步在涨，含义完全不同。

## 三个脚本

| 脚本 | 作用 | 是否联网 |
|---|---|---|
| `cot_backfill.py` | 从 CFTC 公开数据接口拉取全量历史，输出全量 CSV + 按 5 年分段的 CSV | 需要 |
| `cot_prices.py` | 取各品种「报告日收盘」与「最新收盘」，计算盲区窗口涨跌幅 | 需要 Tushare token |
| `cot_cross.py` | 把持仓与价格 join，按 8 格交叉矩阵输出 Markdown | 不需要（价格缺失时自动降级） |

## 品种与口径

覆盖铜、黄金、WTI 原油（实物/金融）、布伦特原油、纳斯达克 100，另有黄金/铜的 Managed Money（基金/CTA）口径。

- 净持仓 = 多头 − 空头
- 回填 CSV 的 Δ净保留 CFTC 的 change 字段口径；交叉表的 ΔNet 1W 用本期净持仓减去上个自然周最后一期的有效净持仓。缺上周数据时留空。
- 52 周分位 = 最近 52 个自然周（含本周）各取截至当前报告日的最后一份有效快照，计算净持仓 ≤ 当前值的占比

## 快速开始

```sh
# 1. 拉全量历史（写入 ./data/）
python3 cot_backfill.py

# 2. 只跑持仓口径，输出交叉表（离线可用）
python3 cot_cross.py

# 3. 指定报告日
python3 cot_cross.py 2026-06-09

# 4. 离线自检：校验交叉矩阵 8 格与极端分位逻辑
python3 cot_cross.py --self-test
```

价格层是可选的：

```sh
export TUSHARE_TOKEN=你的token   # 也可以写进项目根 .env（已在 .gitignore 中）
python3 cot_prices.py --probe    # 先确认每个品种的代理合约能取到数据
python3 cot_cross.py             # 交叉表里就会多出「盲区Δ%」一列
```

没有 token 也能正常出表，只是价格列标记为缺失，结论降级为「仅持仓口径」。换成别的行情源时，只要在 `cot_prices.py` 里替换取数函数并返回同样的收盘价序列即可。

## 输出

`cot_cross.py` 输出一张 Markdown 表，纵轴是持仓方向（加多 / 减多 / 加空 / 减空 …），横轴是盲区窗口的价格方向（涨 / 平 / 跌），每个格子给出该组合的解读口径；极端分位（如 52 周分位 > 90% 或 < 10%）会单独触发提示。

```sh
python3 cot_cross.py > report.md
```

## 数据文件

```
data/
├── cot_weekly_all.csv     全量
├── cot_1995_1999.csv      按 5 年分段
├── cot_2000_2004.csv
├── ...
└── cot_2025_2026.csv
```

重跑 `cot_backfill.py` 会覆盖这些文件。想输出到别处，设环境变量 `COT_OUTPUT_DIR`。

## 注意事项

- CFTC 数据是公开数据，接口无需鉴权；本项目只做抓取与整理。
- 价格层依赖 Tushare Pro 的 `fut_daily` / `index_global` 接口，海外合约覆盖较弱，用高相关的国内主连做代理（铜←CU.SHF、金←AU.SHF、油←SC.INE、纳指←IXIC）。
- 交叉矩阵给出的是**观察框架**，不是交易信号，不构成任何投资建议。

## License

MIT
