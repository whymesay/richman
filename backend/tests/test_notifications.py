import json
import logging
from os import environ
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from requests import PreparedRequest, Response

from backend.app import create_app
from backend.demo import demo_brief
from backend.notifications import brief_notifier_from_env


AAPL = "/api/v1/instruments/XNAS:AAPL"
NOTIFICATION_ENV = "RICHMAN_BRIEF_NOTIFICATION_URLS"
TELEGRAM_TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
TELEGRAM_CHAT = "-1001234567890"
FEISHU_TOKEN = "00000000-0000-4000-8000-000000000001"
DISCORD_ID = "123456789012345678"
DISCORD_TOKEN = "TestDiscordSecret_token_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


class BriefNotificationTest(TestCase):
    def test_brief_delivers_to_each_channel_even_if_feishu_rejects_a_message(self) -> None:
        urls = "\n".join((
            f"tgram://{TELEGRAM_TOKEN}/{TELEGRAM_CHAT}",
            "feishu://invalid%21token",
            f"feishu://{FEISHU_TOKEN}",
            f"discord://{DISCORD_ID}/{DISCORD_TOKEN}",
        ))
        message = "Richman 的 XNAS:AAPL 解读已生成。"
        for feishu_code in (0, 19024):
            with self.subTest(feishu_code=feishu_code):
                replies = {
                    "api.telegram.org": (200, b'{"ok":true,"result":{"message_id":42}}'),
                    "open.feishu.cn": (200, json.dumps({"code": feishu_code}).encode()),
                    "discord.com": (204, b""),
                }

                def respond(_session, request: PreparedRequest, **_options) -> Response:
                    response = Response()
                    response.status_code, response._content = replies[urlsplit(request.url).hostname]
                    return response

                with (
                    patch.dict(environ, {NOTIFICATION_ENV: urls}),
                    patch.object(logging.getLogger("apprise"), "disabled"),
                    patch("requests.sessions.Session.send", autospec=True, side_effect=respond) as transport,
                    self.assertLogs("uvicorn.error.richman.notifications", level="INFO") as logs,
                ):
                    app = create_app(interpret=demo_brief, brief_notifier=brief_notifier_from_env())
                    with TestClient(app) as client:
                        overview = client.get(f"{AAPL}/overview").json()
                        stale = client.post(f"{AAPL}/brief", json={"snapshotId": "0" * 64})
                        self.assertEqual(stale.status_code, 409)
                        transport.assert_not_called()
                        brief = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]})
                        self.assertEqual(brief.status_code, 200, brief.text)
                        self.assertEqual(brief.json()["snapshotId"], overview["snapshotId"])

                self.assertEqual(transport.call_count, 3)
                payloads = {}
                for call in transport.call_args_list:
                    request = call.args[1]
                    url = urlsplit(request.url)
                    self.assertEqual((request.method, url.scheme), ("POST", "https"))
                    payloads[url.hostname] = (url.path, json.loads(request.body))
                path, telegram = payloads["api.telegram.org"]
                self.assertEqual(path, f"/bot{TELEGRAM_TOKEN}/sendMessage")
                self.assertEqual((str(telegram["chat_id"]), telegram["text"]), (TELEGRAM_CHAT, message))
                path, feishu = payloads["open.feishu.cn"]
                self.assertEqual(path.rstrip("/"), f"/open-apis/bot/v2/hook/{FEISHU_TOKEN}")
                self.assertEqual(feishu, {"msg_type": "text", "content": {"text": message}})
                path, discord = payloads["discord.com"]
                self.assertEqual(path, f"/api/webhooks/{DISCORD_ID}/{DISCORD_TOKEN}")
                self.assertEqual(discord["content"], message)
                self.assertCountEqual([record.getMessage() for record in logs.records], [
                    "Invalid brief notification URL at position 2",
                    "Brief notification Telegram SUCCESS",
                    f"Brief notification Feishu {'FAILURE' if feishu_code else 'SUCCESS'}",
                    "Brief notification Discord SUCCESS",
                ])

    def test_brief_without_notification_urls_makes_no_requests(self) -> None:
        with (
            patch.dict(environ, {NOTIFICATION_ENV: ""}),
            patch("requests.sessions.Session.send") as transport,
            TestClient(create_app(interpret=demo_brief, brief_notifier=brief_notifier_from_env())) as client,
        ):
            overview = client.get(f"{AAPL}/overview").json()
            brief = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]})
            self.assertEqual(brief.status_code, 200, brief.text)
            transport.assert_not_called()
