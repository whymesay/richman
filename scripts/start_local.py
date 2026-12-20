"""Run a loopback-only Richman API and Vite together. See README for setup."""

import argparse
from datetime import UTC, date, timedelta
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler


ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def seed_cashflow(client, today: date) -> None:
    """Add synthetic spending through the same validation used for manual entries."""
    month = today.strftime("%Y-%m")
    data = client.get("cashflow", params={"month": month, "currency": "CNY"}).raise_for_status().json()
    if not data["demo"] or data["revision"] != 0:
        raise RuntimeError("收支样例需要空白演示库")
    revision = 0

    def record(period: str, day: int, category: str, amount: float, note: str) -> None:
        nonlocal revision
        if period == month:
            day = min(day, today.day)
        client.post("cashflow/entries", json={
            "revision": revision, "day": f"{period}-{day:02}", "category": category, "currency": "CNY",
            "kind": "income" if category in ("salary", "bonus") else "expense", "amount": amount, "note": note,
        }).raise_for_status()
        revision += 1

    for item, income, food, shopping in zip(
        data["months"][:-1], (16500, 18200, 16800, 16800, 20600),
        (1880, 2156, 1618, 2378, 2050), (1680, 3090, 1180, 2956, 1388), strict=True,
    ):
        period = item["month"]
        record(period, 5, "salary", income, "工资收入")
        record(period, 1, "housing", 4200, "公寓房租")
        record(period, 28, "food", food, "月度餐饮")
        record(period, 28, "shopping", shopping, "日常采购")
    record(month, 1, "housing", 4200, "公寓房租")
    record(month, 2, "bills", 164.30, "电费")
    record(month, 3, "leisure", 25, "音乐订阅")
    record(month, 5, "salary", 16800, "工资收入")
    record(month, 6, "food", 182.50, "周末晚餐")
    record(month, 7, "shopping", 628.99, "生活用品")
    record(month, 8, "education", 239, "专业书籍")
    record(month, 9, "transport", 100, "地铁卡充值")
    record(month, 10, "bonus", 2500, "季度奖金")
    record(month, 11, "food", 46.80, "工作午餐")
    record(month, 12, "leisure", 126, "电影票")
    record(month, 13, "food", 28, "咖啡")
    client.put("cashflow/budget", json={
        "revision": revision, "currency": "CNY", "month": month, "amount": 8900,
    }).raise_for_status()


def seed_wealth_history(client, engine) -> int:
    """Simulate monthly statements before tracking individual positions, without backdating today's prices."""
    statements = [
        (46200, 91400, 3876), (49400, 96280, 2910), (53350, 90524, 5610),
        (53600, 104940, 2620), (59120, 102920, 3210), (63650, 109960, 2830),
        (68400, 103410, 6108), (70720, 115630, 3790), (74970, 120330, 4020),
        (79310, 111730, 4542), (81180, 118262, 2669),
    ]
    clock = engine.now
    cursor = clock().astimezone(UTC).replace(day=1, hour=20, minute=0, second=0, microsecond=0)
    ends = []
    for _ in statements:
        cursor -= timedelta(days=1)
        ends.append(cursor)
        cursor = cursor.replace(day=1)
    lines = [("银行存款合计", "deposit"), ("投资账户月结余额", "other"), ("信用卡待还", "liability")]
    ids = []
    revision = 0
    try:
        for day, values in zip(reversed(ends), statements, strict=True):
            engine.now = lambda stamp=day: stamp
            for i, ((name, category), amount) in enumerate(zip(lines, values, strict=True)):
                draft = dict(revision=revision, name=name, category=category, currency="CNY", amount=amount)
                if ids:
                    client.put(f"wealth/balances/{ids[i]}", json=draft).raise_for_status()
                else:
                    client.post("wealth/balances", json=draft).raise_for_status()
                revision += 1
            value = client.get("wealth?currency=CNY").raise_for_status().json()
            ids = [line["id"] for line in value["current"]["items"]]
            client.post("wealth/snapshots", json={"currency": "CNY", "version": value["version"]}).raise_for_status()
    finally:
        engine.now = clock
    # Replace the statement totals by today's itemized balances and investments.
    for key in ids:
        client.delete(f"wealth/balances/{key}", params={"revision": revision}).raise_for_status()
        revision += 1
    return revision


def seed_company(client, today: date) -> None:
    """Illustrate a research cycle. All the examples below are fictional."""
    path = "companies/XNAS:AAPL/records"
    revision = 0

    def append(kind, **data):
        nonlocal revision
        entry = client.post(path, json={"revision": revision, "data": {"kind": kind, **data}}).raise_for_status().json()
        revision = entry["revision"]
        return entry

    append("profile", industry="消费电子与数字服务", business="硬件销售带来新增用户，订阅服务贡献持续收入。",
           advantage="软硬件协同和跨设备体验有助于留住老用户。",
           risk="换机周期延长、渠道库存上升和服务费率变化。")
    thesis = append("rationale", title="服务收入能否平滑硬件周期？", status="watch",
                    indicator="跟踪续订率、服务毛利率与活跃设备数。",
                    invalidation="续订率连续两季回落，且服务毛利率下降。",
                    note="基期只看到订阅数量增加，尚未验证盈利贡献。",
                    due=str(today + timedelta(days=35)))
    edit = client.post(path, json={"revision": revision, "id": thesis["id"], "data": {
        **thesis["data"], "note": "续订率暂时稳定。还需要拆开价格和新增用户对收入的影响。",
        "due": str(today + timedelta(days=12)),
    }}).raise_for_status().json()
    revision = edit["revision"]
    append("commitment", title="降低渠道库存", speaker="管理层（合成示例）", issued=str(today - timedelta(days=75)),
           due=str(today - timedelta(days=2)), target="在下一次业绩披露前，将渠道库存降至六周以内。",
           status="pending", result=None, resultUrl=None)
    append("event", title="订阅组合调整", day=str(today - timedelta(days=6)), category="strategy", direction="uncertain",
           impact="关注新套餐对续订率的影响，下一次复盘需要拆分促销与留存。")
    for relation, target, segment, mechanism, signal in (
        ("peer", "XNAS:GOOGL", "移动生态", "比较开发者分发渠道与变现效率。", "订阅用户与服务收入增速"),
        ("supplier", "XNAS:MU", "存储器件", "上游报价上涨可能挤压硬件利润。", "合同价与库存周转"),
        ("customer", "XNYS:IBM", "企业部署", "企业换机计划可能影响订单节奏。", "终端采购预算与交付周期"),
    ):
        append("link", relation=relation, target=target, segment=segment, mechanism=mechanism, signal=signal)
    append("valuation", title="订阅增长敏感性（假设）", asOf=str(today), eps=5, price=115, years=3, discount=10,
           cases=[{"growth": growth, "multiple": pe} for growth, pe in ((0, 15), (7, 20), (12, 25))],
           note="演示三组盈利增速与市盈率假设。所有输入均为虚构。")


def seed_sample(directory: Path) -> None:
    """Use the actual API without a network listener, only with a new temporary demo DB."""
    database = directory / "research.sqlite3"
    if (os.environ["RICHMAN_RESEARCH_DB"] != str(database) or database.exists()
            or os.environ["RICHMAN_DATA_MODE"] != "demo"):
        raise RuntimeError("样例只允许写入全新的临时演示库")
    from fastapi.testclient import TestClient
    from backend.app import app

    with TestClient(app, base_url="http://testserver/api/v1/research/") as client:
        before = client.get("wealth").raise_for_status().json()["current"]
        if not before["demo"] or before["revision"] or before["positionRevision"]:
            raise RuntimeError("样例数据库状态不符")
        next_revision = seed_wealth_history(client, app.state.research)
        client.post("portfolio/import?revision=0", json={"csv": (
            "instrumentId,quantity,entryPrice,sector\n"
            "XNAS:QQQ,21,262.55,宽基 ETF\n"
            "ARCX:SPY,13,319.42,宽基 ETF\n"
            "XNAS:SOXX,8,321.76,半导体\n"
            "CRYPTO:BTC-USD,0.048,56200,加密资产\n"
            "CRYPTO:ETH-USD,0.36,3620,加密资产\n"
        )}).raise_for_status()
        # Keep the example ledger unchanged after a small synthetic round trip.
        for side, price in (("buy", 100), ("sell", 103)):
            revision = client.get("portfolio").raise_for_status().json()["revision"]
            client.post("portfolio/trades", json={
                "instrumentId": "XNAS:MU", "side": side, "price": price, "quantity": 5, "fee": 1,
                "revision": revision, "note": "本地样例",
            }).raise_for_status()
        client.post("run", json={"period": "intraday"}).raise_for_status()
        balances = [
            ("日常备用金", "cash", "CNY", 25680.20),
            ("一年期存款", "deposit", "CNY", 48000),
            ("美元活期", "cash", "USD", 1638.92),
            ("信用卡待还", "liability", "CNY", 3348.21),
        ]
        for revision, (name, category, currency, amount) in enumerate(balances, start=next_revision):
            client.post("wealth/balances", json={
                "revision": revision, "name": name, "category": category, "currency": currency, "amount": amount,
            }).raise_for_status()
        wealth = client.get("wealth?currency=CNY").raise_for_status().json()
        client.post("wealth/snapshots", json={"currency": "CNY", "version": wealth["version"]}).raise_for_status()
        seed_cashflow(client, date.today())
        seed_company(client, app.state.research.now().astimezone(UTC).date())


def wait_for(url: str, processes: list[subprocess.Popen]) -> None:
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise SystemExit("服务提前退出，请检查上面的启动日志。")
        try:
            with opener.open(url, timeout=1):
                return
        except (URLError, OSError):
            time.sleep(0.15)
    raise SystemExit(f"服务启动超时，请检查 {url}")


def stop(processes: list[subprocess.Popen]) -> None:
    for process in reversed(processes):
        if process.poll() is None:
            process.terminate()
    for process in processes:
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def serve(api_port: int, port: int, mode: str, landing: str = "/", *, workspace: str = "") -> None:
    vite = ROOT / "frontend/node_modules/vite/bin/vite.js"
    node = shutil.which("node")
    if not node or not vite.is_file():
        raise SystemExit("需要 Node.js 22.12+，并在仓库根目录运行 npm --prefix frontend ci")
    if not 1 <= api_port <= 65535 or not 1 <= port <= 65535 or api_port == port:
        raise SystemExit("请为前端和 API 指定两个不同的有效端口。")
    for number in (api_port, port):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((HOST, number))
            except OSError:
                raise SystemExit(f"无法监听端口 {number}，请用 --port 和 --api-port 选择空闲端口。") from None

    backend = f"http://{HOST}:{api_port}"
    web = f"http://{HOST}:{port}"
    processes = []
    try:
        processes.append(subprocess.Popen([
            sys.executable, "-m", "uvicorn", "backend.app:app", "--host", HOST, "--port", str(api_port),
            "--log-level", "warning",
        ], cwd=ROOT, env={**os.environ, "RICHMAN_PORT": str(port)}))
        wait_for(f"{backend}/api/v1/research/status", processes)
        processes.append(subprocess.Popen([
            node, str(vite), "--host", HOST, "--port", str(port), "--strictPort", "--logLevel", "warn",
        ], cwd=ROOT / "frontend", env={**os.environ, "RICHMAN_API_TARGET": backend,
                                      "VITE_RICHMAN_LOCAL_WORKSPACE": workspace}))
        wait_for(f"{web}/api/v1/research/status", processes)
        print(f"\nRichman · {mode}   {web}{landing}\n按 Ctrl+C 停止前后端服务。", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(0.5)
        raise SystemExit("服务意外退出，已停止本次启动的其他进程。")
    finally:
        stop(processes)


def main() -> None:
    parser = argparse.ArgumentParser(description="启动本地 Richman，默认连接真实行情并使用独立的正式归档。")
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--sample", action="store_true", help="使用带示例持仓、资产、负债和月度收支的临时离线库")
    flags.add_argument("--demo", action="store_true", help="使用无持仓的临时离线库")
    flags.add_argument("--claude-gateway", action="store_true",
                       help="使用 Claude Code 本机网关，关闭研究调度并默认使用独立的公开数据归档")
    parser.add_argument("--company-agent", action="store_true",
                        help="自动跟踪持仓和自选公司，使用研究模型或另加 --claude-gateway 使用本机网关。可能产生费用。")
    parser.add_argument("--claude-model", help="与 --claude-gateway 一起使用的模型路由，例如 claude-sonnet-4-5")
    parser.add_argument("--autopilot", action="store_true",
                        help="需 --claude-gateway，主动监测公开信号，模型默认不限次数和金额，自动数据请求默认每天 16 次")
    parser.add_argument("--with-personal", action="store_true",
                        help="与 --claude-gateway 一起使用，在正式终端复用独立的公开数据缓存和模型额度")
    parser.add_argument("--port", type=int, help="前端端口，正式版 5174，演示版 5173")
    parser.add_argument("--api-port", type=int, help="后端端口，正式版 8001，演示版 8000")
    args = parser.parse_args()
    if args.company_agent:
        if args.demo or args.sample:
            parser.error("演示模式不会访问外部研究服务")
        if args.claude_gateway:
            args.with_personal = True
        os.environ.update(RICHMAN_COMPANY_AGENT="1", RICHMAN_RESEARCH_AUTO="0")
    if args.claude_model and not args.claude_gateway:
        parser.error("--claude-model 需要同时指定 --claude-gateway")
    if args.claude_model and (not args.claude_model.isprintable() or len(args.claude_model) > 120):
        parser.error("--claude-model 无效")
    if args.autopilot and not args.claude_gateway:
        parser.error("--autopilot 需要同时指定 --claude-gateway")
    if args.with_personal and not args.claude_gateway:
        parser.error("--with-personal 需要同时指定 --claude-gateway")
    offline = args.demo or args.sample
    api_port = (8000 if offline else 8001) if args.api_port is None else args.api_port
    port = (5173 if offline else 5174) if args.port is None else args.port
    if not offline:
        os.environ["RICHMAN_DATA_MODE"] = "live"
        if args.claude_gateway:
            os.environ.update(RICHMAN_CLAUDE_ENABLED="1", RICHMAN_CLAUDE_PROFILE="local_gateway",
                              RICHMAN_RESEARCH_AUTO="0", RICHMAN_RADAR_ENABLED="1" if args.autopilot else "0")
            if args.claude_model:
                os.environ["RICHMAN_CLAUDE_MODEL"] = args.claude_model
            public = os.getenv("RICHMAN_PUBLIC_RESEARCH_DB") or str(Path.home() / ".cache/richman/research-public.sqlite3")
            if args.with_personal:
                personal = os.getenv("RICHMAN_RESEARCH_DB") or str(Path.home() / ".cache/richman/research-live.sqlite3")
                def absolute(name: str) -> Path:
                    # The server process is started with the repository as its cwd.
                    return (ROOT / Path(name).expanduser()).resolve()

                first, second = absolute(personal), absolute(public)
                if first == second or (first.exists() and second.exists() and first.samefile(second)):
                    parser.error("个人研究库和公开研判库必须使用不同路径")
                os.environ.update(RICHMAN_RESEARCH_DB=personal, RICHMAN_PUBLIC_RESEARCH_DB=public)
            else:
                # Use the same archive and budget as the public MCP and health check,
                # even in shells that export the general terminal's database.
                os.environ.update(RICHMAN_RESEARCH_DB=public, RICHMAN_PUBLIC_RESEARCH_DB=public)
            label = "个人终端与独立公开研判" if args.with_personal else "公开数据研判"
            label += " · 主动预警" if args.autopilot else " · 仅手动调用"
            if args.company_agent:
                label = "公司自动研究 · 个人库与公开数据分开保存"
            serve(api_port, port, label, "/companies" if args.company_agent else "/workspace/radar" if args.autopilot else "/workspace/claude",
                  workspace="paired" if args.with_personal else "public")
        else:
            if args.company_agent:
                serve(api_port, port, "公司自动研究", "/companies")
            else:
                serve(api_port, port, "真实行情")
        return
    with TemporaryDirectory(prefix="richman-demo-") as temp:
        for key in list(os.environ):
            if key.startswith(("RICHMAN_", "OPENAI_")):
                del os.environ[key]
        os.environ.update(RICHMAN_DATA_MODE="demo", RICHMAN_POLYMARKET_MODE="demo",
                          RICHMAN_RESEARCH_DB=str(Path(temp) / "research.sqlite3"))
        if args.sample:
            sys.path.insert(0, str(ROOT))
            os.environ["RICHMAN_RESEARCH_AUTO"] = "0"
            seed_sample(Path(temp))
            del os.environ["RICHMAN_RESEARCH_AUTO"]
        serve(api_port, port, "离线样例 · 退出后不保存", "/?view=wealth" if args.sample else "/")


def shutdown(signum, frame) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, shutdown)
    try:
        main()
    except KeyboardInterrupt:
        pass
