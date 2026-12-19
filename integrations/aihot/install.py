"""Reproduce the local finance edition without vendoring a nested git repository."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1] / ".aihot-upstream"
UPSTREAM = "https://github.com/KKKKhazix/AIHOT.git"
REVISION = "b8563eb69dc64790a650887bb8294f4e9a8ee58d"
CATEGORIES = (
    ("power", "电力负荷", "orange", "分区实际负荷、日前预测误差、能源供应、机组及电网约束。"),
    ("compute", "算力投资", "indigo", "数据中心资本开支、云订单、服务器、加速器、高带宽内存和网络设备的供需。"),
    ("operations", "服务中断", "violet", "云服务或关键设施中断、受影响地区和恢复状态。恢复与故障需分别标注。"),
    ("macro", "宏观政策", "turquoise", "利率、通胀、就业与金融监管。区分提案、决定、执行和修订。"),
    ("flows", "资金流动", "green", "基金净发行、期货仓位、跨境资本与银行流动性。标明频率和口径。"),
    ("industry", "公司披露", "purple", "财报、业绩指引、资本配置、合同、并购与监管文件。"),
)
ENTITIES = {
    "federal-reserve": ("美联储", ["Federal Reserve", "FOMC"]),
    "us-eia": ("美国能源信息署", ["EIA", "U.S. Energy Information Administration"]),
    "micron": ("美光", ["Micron Technology", "Micron"]),
    "pjm": ("PJM", ["PJM Interconnection"]),
}
OWNERS = dict(fed="federal-reserve", eia="us-eia", cloud="google", azure="microsoft", nvda="nvidia")


def git(*args, cwd=None):
    return subprocess.check_output(["git", "-C", str(cwd or ROOT), *args], text=True).strip()


def original(path):
    return git("show", REVISION + ":" + path) + "\n"


def encode(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def edition():
    feeds = json.loads((HERE.parents[1] / "backend/radar_feeds.json").read_text())
    sources = [dict(id="richman-" + key, name=data["name"], kind="rss", tier="T1",
                    config={"feedUrl": data["url"], "_aihot": {"initialBackfillLimit": 8}},
                    owner_entity_id=OWNERS[key], participation_mode="editorial",
                    interval_minutes=data["minutes"], tags=["官方", data["category"]],
                    site_fulltext=False, syndicate_fulltext=False) for key, data in feeds.items()]
    yield "industry/sources.json", encode({"sources": sources})
    # Preserve upstream entity and technical topic IDs for old links, including search aliases.
    pack = json.loads(original("industry/topics.json"))
    topics = [dict(slug=key if key != "industry" else "disclosures", name=label,
                   group="field", tags=[label], definition=guide) for key, label, _, guide in CATEGORIES]
    financial = [dict(slug=k, name=n, group="company", entityId=k, definition=f"跟踪{n}的公开数据与原始披露。")
                 for k, (n, _) in ENTITIES.items()]
    pack["topics"] = topics + financial + pack["topics"]
    pack["groups"][0].update(name="公司与机构", blurb="从官方披露和数据核对投资、产能和政策变化")
    pack["groups"][1].update(name="行业与技术", blurb="跟踪电力、算力、资金流和政策传导")
    yield "industry/topics.json", encode(pack)
    cats = [dict(key=k, label=name, section=name, tagColor=color, guide=guide) for k, name, color, guide in CATEGORIES]
    text = original("industry/taxonomy.ts")
    # Keep AI technology subcategories for historic links and specialist reports.
    initial = text.index("[", text.index("export const CATEGORIES")) + 1
    text = text[:initial] + encode(cats[:-1]).strip()[1:-1] + "," + text[initial:]
    text = text.replace('label: "行业", feedLabel: "行业动态", section: "行业动态"',
                        'label: "公司披露", feedLabel: "公司披露", section: "公司披露"')
    text = text.replace("export const TOPIC_TAGS = [", "export const TOPIC_TAGS = [\n  " +
                        ", ".join(json.dumps(t["name"], ensure_ascii=False) for t in topics) + ",")
    entities = {k: dict(name=n, displayTag=None, aliases=a, orgNames=a, ownerOnly=True) for k, (n, a) in ENTITIES.items()}
    start = text.index(" = {", text.index("export const ENTITIES:")) + 4
    text = text[:start] + encode(entities).strip()[1:-1] + "," + text[start:]
    text = text.replace("  entities: [", "  entities: [\n" + (HERE / "entities.txt").read_text())
    yield "industry/taxonomy.ts", text
    text = original("industry/english.ts")
    titles = ["Power demand", "Compute investment", "Service disruption",
              "Monetary policy", "Capital flows", "Company disclosures"]
    for idx, (key, label, _, _) in enumerate(CATEGORIES):
        name = titles[idx]
        if key != "industry":
            text = text.replace('  "ai-models": { label:', f'  {key}: {{ label: "{name}", feedLabel: "{name}", section: "{name}" }},\n  "ai-models": {{ label:')
            text = text.replace("  industry: { name:", f'  {key}: {{ name: "{name}", definition: "Official releases on {name.lower()}." }},\n  industry: {{ name:')
        text = text.replace('TAG_EN: Record<string, string> = {', f'TAG_EN: Record<string, string> = {{\n  "{label}": "{name}",')
    text = text.replace('Industry News', 'Company disclosures')
    additions = {"disclosures": "Financial disclosures", "federal-reserve": "Federal Reserve",
                 "us-eia": "US Energy Information Administration", "micron": "Micron", "pjm": "PJM"}
    for key, name in additions.items():
        text = text.replace("  industry: { name:", f'  "{key}": {{ name: "{name}", definition: "{name} releases and filings." }},\n  industry: {{ name:')
    yield "industry/english.ts", text
    path = "packages/backend/src/publication/search-index.ts"
    yield path, original(path).replace('(["ai-models", "ai-products", "industry", "paper", "tip", "opinion"] as const)',
                                       "Array.from(new Set(CATEGORY_KEYS.map(toPublicApiCategory).filter((k) => k !== null)))")
    text = original("site/site.ts").replace("MyHOT", "Richman").replace('subject: "AI"', 'subject: "市场"')
    for before, after in [
        ("AI 行业动态 · 每日精选与日报", "公开投研 · 产业信号与风险预警"),
        ("AI 主题：公司与模型、技术方向、内容形态的最新动态", "公开投研 · 从能源与算力跟踪到公司披露"),
        ("一批 AI 信源", "公开财经和能源信源"), ("值得关注的 AI 动态", "从原始披露追踪产业变化"),
        ('"AI 资讯", "AI 新闻", "AI 日报", "AI 行业动态"', '"公开投研", "算力投资", "电力负荷", "宏观政策"'),
        ('"AI 圈每天都有新动静，", "值得看的，只有几条。"', '"从公开信号出发，", "核对产业链上的变化。"'),
    ]:
        text = text.replace(before, after)
    yield "site/site.ts", text
    for name in ("prefilter", "rules-domain"):
        yield f"industry/prompts/{name}.md", (HERE / f"{name}.md").read_text()
    score = original("industry/prompts/selection-score.md")
    score = score[:score.index("{{siteName}} 的读者")] + "读者关注公开披露和能复核的产业变化。\n\n" + score[score.index("## 输入安全边界"):]
    score = score[:score.index("## 品味规则")] + (HERE / "scoring.md").read_text() + score[score.index("## 事件、转述"):]
    yield "industry/prompts/selection-score.md", score
    yield "industry/prompts/structure.md", original("industry/prompts/structure.md").replace("与 AI 相关", "与投研相关")
    # Share the upstream parser exactly. Never hand the fork the ability to choose
    # a network target, download an article or charge another model in this path.
    path = "packages/backend/src/sources/rss.ts"
    yield path, original(path).replace("  requireOk(res);", """  requireOk(res);
  return parseRssDocument(source, res, validator);
}

export function parseRssDocument(source: SourceRow, res: { url: string; text(): string }, validator: ListingValidator): RssRead {""")
    yield "scripts/richman-feed.ts", (HERE / "read.ts").read_text()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="install locked dependencies with lifecycle scripts disabled")
    mode.add_argument("--check", action="store_true", help="offline check of the pinned worktree and parser, no changes")
    args = parser.parse_args()
    if not ROOT.exists():
        if args.check:
            raise SystemExit("AIHOT not installed. Run integrations/aihot/install.py --install first.")
        # Network interruptions should leave the final path free for the next attempt.
        with TemporaryDirectory(dir=ROOT.parent, prefix=".aihot-fetch-") as folder:
            target = Path(folder) / "checkout"
            target.mkdir()
            git("init", "--quiet", cwd=target)
            git("remote", "add", "origin", UPSTREAM, cwd=target)
            git("fetch", "--depth=1", "origin", REVISION, cwd=target)
            git("checkout", "--detach", REVISION, cwd=target)
            if ROOT.exists():
                raise SystemExit("Another installation finished. Rerun the command.")
            target.rename(ROOT)
    if ROOT.is_symlink() or not (ROOT / ".git").is_dir():
        raise SystemExit("Expected a standalone checkout at " + str(ROOT))
    if git("rev-parse", "HEAD") != REVISION:
        raise SystemExit("Unexpected AIHOT revision. Use a separate clean checkout of the pinned version.")
    files = list(edition())
    for path, data in files:
        target = ROOT / path
        if target.resolve() != target or not target.is_relative_to(ROOT):
            raise SystemExit("Unexpected path in AIHOT checkout: " + path)
        if args.check and (not target.is_file() or target.read_text() != data):
            raise SystemExit("Financial adaptation differs: " + path)
        if target.exists() and target.read_text() != data and (
                path == "scripts/richman-feed.ts" or target.read_text() !=
                subprocess.check_output(["git", "-C", str(ROOT), "show", REVISION + ":" + path], text=True)):
            raise SystemExit("Preserving local edits in " + path)
    if args.check:
        sample = ("<rss version='2.0'><channel><item><title>Grid update</title>"
                  "<link>https://www.eia.gov/example</link><pubDate>Thu, 17 Dec 2026 12:00:00 GMT</pubDate>"
                  "</item></channel></rss>")
        result = subprocess.check_output(["node", "scripts/richman-feed.ts", "richman-eia"], input=sample,
                                         cwd=ROOT, text=True, timeout=15)
        if json.loads(result) != [{"title": "Grid update", "url": "https://www.eia.gov/example",
                                   "published": "2026-12-17T12:00:00.000Z", "updated": None}]:
            raise SystemExit("Unexpected offline parser output")
    else:
        for path, data in files:
            target = ROOT / path
            if not target.exists() or target.read_text() != data:
                target.write_text(data)
    if args.install:
        subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=ROOT, check=True)
    print("Richman financial feeds", REVISION)


if __name__ == "__main__":
    main()
