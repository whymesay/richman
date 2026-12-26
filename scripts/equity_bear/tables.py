"""Human-readable UTF-8 tables from the two audited archives, keeping all neutral and unresolved rows."""

import argparse
import csv
import json
from collections import Counter
from datetime import date
from pathlib import Path

from .audit import tables

LABELS = {"bearish": "看空", "bullish": "看多", "neutral": "中性"}
NAMES = {
    "original": "原规则",
    "candidate": "固定候选",
    "fixed": "固定候选",
    "yearly": "年度模型",
    "candidateLong": "固定同股全多",
    "fixedLong": "固定同股全多",
    "yearlyLong": "年度同股全多",
    "universe": "合格池等权",
    "spy": "SPY 同窗",
    "ijr": "IJR 同窗",
    "iwm": "IWM 同窗",
    "spyHold": "SPY 连续持有",
    "ijrHold": "IJR 连续持有",
    "iwmHold": "IWM 连续持有",
}
SIDES = {"bear": "看空", "bull": "看多", "all": "合计"}
TRIAL = ("original", "candidate")
EXTRA = ("original", "fixed", "yearly")
SCORES = {"score": "固定偏空分", "fixedScore": "固定偏空分", "yearlyScore": "年度偏空分"}
FIELDS = {
    "growth": "收入同比%",
    "margin": "利润率变化（百分点）",
    "multiple": "市盈率",
    "rank": "市盈率分位%",
    "cover": "回补天数",
    "accrual": "应计比率",
    "investment": "资产增速",
    "profit": "营业利润与资产比",
    "yield": "盈利收益率",
    "drift": "残差动量",
    "reversal": "5日相对涨幅对数",
}
ADDED = {
    "idio63": "63日残差波动",
    "max21": "21日最大日对数涨幅",
    "reaction": "披露后相对弱势",
    "positionChange": "回补天数对数变化",
}


def save(path, header, data):
    def safe(item):
        if isinstance(item, str) and item.lstrip().startswith(("=", "-", "+", "@")):
            return "'" + item
        return item

    with path.open("x", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in data:
            if len(row) != len(header):
                raise ValueError("column_count")
            writer.writerow([safe(v) for v in row])


def load(file):
    return json.loads(file.read_bytes())


def decisions(path, report, rows, history, methods, pending, volatility):
    fields = {**FIELDS, **(ADDED if methods == EXTRA else {})}
    scores = ("score",) if methods == TRIAL else ("fixedScore", "yearlyScore")
    heads = [
        "股票",
        "CIK",
        "组别",
        "判断日",
        *[NAMES[k] for k in methods],
        "收盘价",
        "趋势",
        "相对强弱",
        "经营",
        "估值",
        *[SCORES[k] for k in scores],
        "公司申报日",
        "申报编号",
        "FINRA结算日",
        *fields.values(),
        "63日特有波动%（原规则看空完整日期及前瞻）",
    ]
    if methods == EXTRA:
        heads.extend(["基金持仓截至", "基金申报日", "持仓编号", "隐含价格偏差%"])
    if pending:
        heads.extend(["预计入场", "预计到期", "状态"])
    else:
        heads.extend(
            [
                "入场日",
                "到期日",
                "状态",
                "缺价日",
                "所属判断日完整",
                "开盘",
                "收盘",
                "股价涨跌%",
                "股息%",
                "SPY涨跌%",
                "IJR涨跌%",
                *(["IWM涨跌%"] if methods == EXTRA else []),
                *[NAMES[k] + "模拟净回报%" for k in methods],
                "空头盘中最大逆向涨幅%",
                "空头最大单日涨幅%",
                "最大涨幅日",
                "期间首个定期申报",
                "申报号",
            ]
        )

    def values():
        for r in tables(rows):

            def num(k):
                return float(r[k]) if r[k] else None

            base = [
                r["symbol"],
                r["cik"],
                r["group"],
                r["signal"],
                *[LABELS[r[k]] for k in methods],
                num("price"),
                *[LABELS[r[k]] for k in ("trend", "strength", "operations", "valuation")],
                *map(num, scores),
                r["filed"],
                r["accession"],
                r["settlement"],
                *map(num, fields),
                volatility.get(r["symbol"] + r["signal"]),
            ]
            if methods == EXTRA:
                base.extend([r["holdingEnd"], r["holdingFiled"], r["holdingRef"], num("anchorDifferencePct")])
            if pending:
                yield [*base, report["forward"]["entry"], report["forward"]["exit"], "待验证"]
                continue
            ok = r["status"] == "complete"
            nets = []
            for method in methods:
                position = r[method]
                if not ok or position == "neutral":
                    nets.append(None)
                    continue
                change = num("move") + num("dividendPct")
                days = (date.fromisoformat(r["exit"]) - date.fromisoformat(r["entry"])).days
                nets.append(change - 0.2 if position == "bullish" else -change - 0.2 - 3 * days / 365)
            yield [
                *base,
                r["entry"],
                r["exit"],
                "已到期" if ok else "结果未知",
                r.get("missingDays", ""),
                "否" if r["signal"] in report["gapDates"] else "是",
                *map(num, ("open", "close", "move", "dividendPct", "spyMove", "ijrMove")),
                *([num("iwmMove")] if methods == EXTRA else []),
                *nets,
                *history.get(r["symbol"] + r["signal"], [None] * 5),
            ]

    save(path, heads, values())


def pending_rows(main: Path, directory: Path):
    pending = load(main / "watchlist/pending.json")
    heads = [
        "判断日", "预计入场", "预计到期", "状态", "股票", "公司", "CIK", "样本", "组别", "原规则", "固定候选", "年度模型",
        "收盘美元", "20日涨跌%", "较SPY百分点", "SMA20", "SMA50", "下日趋势下界", "下日趋势上界", "63日特有波动%",
        "技术趋势", "相对强弱", "经营", "估值", "市盈率", "自身分位%", "财报截至", "申报日", "滚动营收百万美元",
        "上年营收百万美元", "营收增长%", "滚动营业利润百万美元", "上年营业利润百万美元", "营业利润率变化百分点",
        "回补天数", "FINRA结算", "SEC公司披露", "基金披露日", "基金持仓编号",
    ]
    data = []
    for r in pending["rows"]:
        url = "https://www.sec.gov/Archives/edgar/data/" + str(int(r["cik"])) + "/"
        ref = r["ref"]
        data.append([
            pending["signal"], pending["entry"], pending["exit"], "待验证", r["symbol"], r["name"], r["cik"],
            "小盘主检验" if r["sample"] == "small" else "IWM补充复核", r["group"],
            LABELS[r["original"]], LABELS[r["fixed"]], LABELS.get(r["yearly"]),
            *[r[k] for k in ("price", "move20", "relative", "sma20", "sma50", "lower", "upper", "vol")],
            *[LABELS[r[k]] for k in ("trend", "strength", "operations", "valuation")],
            *[r[k] for k in ("multiple", "rank", "end", "filed", "revenue", "priorRevenue", "growth",
                             "profit", "priorProfit", "margin", "cover", "settlement")],
            url + ref.replace("-", "") + "/" + ref + "-index.htm", r["holdingFiled"], r["holdingRef"],
        ])
    save(directory/"前瞻研究清单.csv", heads, data)
    save(directory/"原规则看空清单.csv", heads, [d for d, r in zip(data, pending["rows"], strict=True)
                                        if r["original"] == "bearish"])


def export(main: Path, directory: Path):
    readings = load(main / "diagnostics/readings.json")
    exposure = load(main / "diagnostics/exposure.json")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    pending_rows(main, directory)
    agreement = load(main / "watchlist/agreement.json")
    labels = {"all": "全部", **LABELS}
    fields = ("calls", "issuers", "dates", "hit", "profit", "loss10", "mean", "winningYears", "years")
    save(directory/"原规则看空与固定候选对照.csv",
         ["完整日期样本", "固定候选方向", "原规则看空", "公司", "日期", "下跌", "净盈利", "净亏至少10%",
          "逐笔平均净收益%", "逐笔均值为正的年数", "有记录年数"],
         ([name, labels[r["fixed"]], *[r[k] for k in fields]]
          for sample, name in (("small", "小盘主检验"), ("iwm", "IWM补充复核")) for r in agreement[sample]))
    calls, gains, by_year, quota, diagnostics = [], [], [], [], []
    risks = []
    for name, root, methods in (("小盘主检验", main, TRIAL), ("IWM补充复核", main / "external", EXTRA)):
        primary = methods == TRIAL
        sample = "small" if primary else "iwm"
        volatility = readings[sample]
        review = exposure[sample]
        for key, label in (("spike", "逆向涨至少10%"), ("loss", "净亏至少10%"), ("gain", "净赚至少10%"), ("miss", "未跌")):
            item = review["events"][key]
            risks.append([name, label, review["n"], review["missing"],
                          *[item[k] for k in ("n", "dates", "point", "low", "high")]])
        web = root / "web"
        report = load(web / ("summary.json" if primary else "overview.json"))
        history = load(web / "paths.json")
        data = report["overall"] if primary else report
        total = data["summary"] if primary else data["all"]
        pending = root / ("results/waiting.csv.gz" if primary else "next/waiting.csv.gz")
        decisions(
            directory / (name + "-历史判断.csv"),
            report,
            root / "results/outcomes.csv.gz",
            history,
            methods,
            False,
            volatility,
        )
        decisions(directory / (name + "-待验证.csv"), report, pending, history, methods, True, volatility)
        for q in report["cover"]["quotas"]:
            for k in methods:
                quota.append([name, q["day"], q["group"], NAMES[k], q["n"], *q[k]])
        for k in methods:
            for side, title in SIDES.items():
                b = report["bounds"][k][side]
                calls.append(
                    [
                        name,
                        NAMES[k],
                        title,
                        b["hits"],
                        b["n"],
                        b["unknown"],
                        b["low"],
                        b["high"],
                        100 * b["n"] / report["cover"]["eligible"],
                    ]
                )
            s = data["shorts"][k]
            diagnostics.append(
                [
                    name,
                    NAMES[k],
                    total[k]["bearIssuers"],
                    total[k]["bearRecallPct"],
                    s["n"],
                    s["miss"],
                    s["missInRally"],
                    s["missButLag"],
                    s["hitButLoss"],
                    s["profit"],
                    s["whenRightPct"],
                    s["whenWrongPct"],
                    s["breakevenPct"],
                    s["meanPct"],
                    s["context"]["lossSharePct"],
                    report["pathRisk"][k]["spike"]["n"],
                ]
            )
        for k, value in data["costs"]["base"].items():
            gains.append(
                [
                    name,
                    NAMES[k],
                    value,
                    data["costs"]["zero"][k],
                    data["costs"]["stress"][k],
                    data["drawdowns" if not primary else "drawdownPct"].get(k),
                ]
            )
        for y in data["years"]:
            for k in methods:
                observed = y[k]
                gains_by_name = y["netPct" if primary else "capital"]
                by_year.append(
                    [
                        name,
                        y["year"],
                        NAMES[k],
                        y["days" if primary else "dates"],
                        observed["bearHits"],
                        observed["bear"],
                        observed["hits"],
                        observed["calls"],
                        gains_by_name[k],
                        gains_by_name["spy"],
                        gains_by_name["ijr"],
                        gains_by_name.get("iwm"),
                    ]
                )
    save(
        directory / "方向准确率.csv",
        ["研究", "规则", "方向", "命中", "判断", "未知", "准确率下界%", "准确率上界%", "覆盖率%"],
        calls,
    )
    save(
        directory / "扣费收益与敏感性.csv",
        ["研究", "组合", "标准累计%", "零成本累计%", "双倍成本累计%", "标准期末最大回撤%"],
        gains,
    )
    save(
        directory / "逐年复核.csv",
        [
            "研究",
            "年",
            "规则",
            "期数",
            "看空命中",
            "看空总数",
            "多空命中",
            "多空总数",
            "净回报%",
            "SPY同窗%",
            "IJR同窗%",
            "IWM同窗%",
        ],
        by_year,
    )
    save(
        directory / "逐日覆盖.csv", ["研究", "判断日", "分组", "规则", "合格股票", "看空", "看多", "中性"], quota
    )
    save(
        directory / "看空错因.csv",
        [
            "研究",
            "规则",
            "涉及公司",
            "下跌识别率%",
            "看空",
            "未跌",
            "未跌且SPY上涨",
            "跑输SPY但未跌",
            "跌了仍未盈利",
            "净盈利",
            "判断对平均净收益%",
            "判断错平均净收益%",
            "保本命中率%",
            "平均净收益%",
            "最差一成占亏损比%",
            "盘中逆向上涨至少10%",
        ],
        diagnostics,
    )
    save(directory/"特有波动与做空风险.csv",
         ["样本", "事后情形", "原规则看空", "波动缺失", "次数", "可比日期", "AUC%", "99.375%下界", "99.375%上界"], risks)
    print("Saved", len(list(directory.glob("*.csv"))), "public tables", dict(Counter(q[0] for q in quota)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("folder", type=Path)
    args = cli.parse_args()
    export(args.archive, args.folder)
