"""Optional on-device notices for the local Mac. No network or browser session."""
from datetime import timedelta
import os
import subprocess
import sys
from typing import Literal

from pydantic import BaseModel

from .models import UtcDatetime
from .research_radar_store import active, inbox_rows, policy

EXECUTABLE = "/usr/bin/osascript"
SCRIPT = """on run argv
    display notification (item 1 of argv) with title "Richman · 主动预警"
end run"""
# Only fixed labels can enter the notification. Never interpolate a feed title,
# model response, a filename or user data into AppleScript, even in summary mode.
TOPICS = {"ticDivergence": "境外官方与其余投资者分歧", "policySplit": "议息窗口融资分歧", "rateTransmission": "融资与半导体交叉核查", "chipDivergence": "半导体相对走势", "capitalRotation": "季度股债交易", "capexCycle": "云厂商投入与供应商回款", "grid": "PJM 用电", "gridDemand": "PJM 实测与天气", "reserves": "银行准备金", "funding": "隔夜融资",
          "curve": "美债收益率", "realRates": "实际利率", "positions": "期货持仓",
          "MU": "美光财报", "NVDA": "英伟达财报", "AAPL": "苹果财报", "MSFT": "微软财报"}
LABELS = {"opportunity": "机会线索", "risk": "风险提示", "mixed": "双向观察"}


def available():
    return sys.platform == "darwin" and os.access(EXECUTABLE, os.X_OK)


class DesktopStatus(BaseModel):
    available: bool
    attemptedAt: UtcDatetime | None
    state: Literal["pending", "submitted", "failed"] | None


def status(db, now):
    row = db.execute("SELECT attempted,outcome FROM radar_desktop WHERE id=1").fetchone()
    result = DesktopStatus(available=available(), attemptedAt=row and row[0], state=row and row[1])
    if result.state == "pending" and result.attemptedAt and result.attemptedAt < now - timedelta(minutes=1):
        result.state = "failed"
    return result


def _submit(message):
    try:
        return subprocess.run([EXECUTABLE, "-e", SCRIPT, message], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              cwd="/", env={"PATH": "/usr/bin:/bin"}, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def deliver(store, token, now):
    if not available():
        return
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        mode = policy(db).desktop
        if mode == "off" or not active(db, now, token):
            return
        after, last = db.execute("SELECT after_stamp,attempted FROM radar_desktop WHERE id=1").fetchone()
        if last and last > (now - timedelta(minutes=5)).isoformat():
            return
        # One summary per batch. Seen items, older notices, interval replays
        # and expired episodes without a new check do not qualify.
        stamp = now.isoformat()
        cutoff = max(after, (now - timedelta(hours=1)).isoformat())
        items = [r for r in inbox_rows(db, now) if r[4] and cutoff < r[1] <= stamp]
        if not items:
            return
        first, watermark, _, state, *_ = items[0]
        message = "有新的重点预警，请查看本机收件箱。"
        if mode == "summary":
            topic, direction = db.execute("""SELECT json_extract(payload,'$.topic'),json_extract(payload,'$.direction')
                                              FROM radar_event WHERE id=?""", (first,)).fetchone()
            label = "后续复核" if state == "followup" else LABELS.get(direction, "重点预警")
            message = TOPICS.get(topic, "公开市场") + " · " + label
            if len(items) > 1:
                message += "，另有新提醒"
            if state in ("ready", "cached"):
                message += "。研判已就绪"
        db.execute("UPDATE radar_desktop SET after_stamp=?,attempted=?,outcome='pending' WHERE id=1",
                   (watermark, stamp))
    outcome = "submitted" if _submit(message) else "failed"
    with store.connect() as db:
        db.execute("UPDATE radar_desktop SET outcome=? WHERE id=1 AND attempted=? AND after_stamp=?",
                   (outcome, stamp, watermark))
