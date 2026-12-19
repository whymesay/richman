"""Bound both byte counts without enabling decoding on the other data paths."""

from datetime import timedelta
from gzip import compress
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx

from backend.research_public import cached_feed, public_usage, refresh_feed
from backend.research_sources import _fetch
from backend.research_store import ResearchStore
from backend.tests.test_research_public import CSV, NOW

URL = "https://example.org/data"


class Chunks(httpx.SyncByteStream):
    def __init__(self, raw, step):
        self.raw, self.step = raw, step

    def __iter__(self):
        for i in range(0, len(self.raw), self.step):
            yield self.raw[i:i + self.step]


def encoded(raw, step=7, encoding="gzip", length=None):
    headers = {"Content-Encoding": encoding}
    if length is not None:
        headers["Content-Length"] = str(length)
    return httpx.Response(200, headers=headers, stream=Chunks(raw, step))


class PublicTransferTest(TestCase):
    def test_compressed_and_uncompressed_return_the_same_snapshot_but_use_wire_bytes(self):
        plain = CSV
        zipped = compress(plain)
        seen = []
        responses = iter([encoded(zipped, 1), httpx.Response(200, stream=Chunks(plain, 3)),
                          encoded(zipped[:-2])])

        def reply(req):
            seen.append(req.headers["Accept-Encoding"])
            return next(responses)

        store = ResearchStore()
        self.addCleanup(store.close)
        with patch("backend.research_public._client", side_effect=lambda: httpx.Client(
                headers={"Accept-Encoding": "identity"}, transport=httpx.MockTransport(reply))):
            refresh_feed(store, "fred", NOW)
            first = cached_feed(store, "fred")
            self.assertEqual(first.state, "ok")
            self.assertEqual(public_usage(store, "fred", NOW).bodyBytesToday, len(zipped))
            tomorrow = NOW + timedelta(days=1)
            refresh_feed(store, "fred", tomorrow)
            second = cached_feed(store, "fred")
            self.assertEqual(first.batch, second.batch)
            self.assertEqual(public_usage(store, "fred", tomorrow).bodyBytesToday, len(plain))
            later = tomorrow + timedelta(days=1)
            refresh_feed(store, "fred", later)
            failed = cached_feed(store, "fred")
            self.assertEqual(failed.state, "unavailable")
            self.assertEqual(failed.batch, first.batch)
            self.assertEqual(failed.fetchedAt, tomorrow)
            self.assertEqual(public_usage(store, "fred", later).bodyBytesToday, len(zipped) - 2)
        self.assertEqual(seen, ["gzip"] * 3)

    def test_rejects_invalid_frames_truncation_and_oversize_before_parsing(self):
        raw = compress(b"x" * 1024)
        for response in [encoded(raw + raw), encoded(raw + b"garbage"), encoded(raw[:-1]),
                         encoded(raw[:-5] + b"12345"), encoded(raw, encoding="gzip, br"),
                         encoded(raw, length=1025), encoded(compress(b"x" * 1025)),
                         encoded(compress(b"y" * 1_000_000), step=1024)]:
            parse = Mock()
            with httpx.Client(transport=httpx.MockTransport(lambda req: response)) as client:
                self.assertIsNone(_fetch(client, URL, parse, allow_gzip=True, max_bytes=1024))
                parse.assert_not_called()
        for allow in [True, False]:
            with httpx.Client(transport=httpx.MockTransport(lambda req: encoded(raw, 1))) as client:
                self.assertEqual(_fetch(client, URL, len, allow_gzip=allow, max_bytes=1024), 1024 if allow else None)

    def test_does_not_decode_past_the_wire_limit_even_when_header_absent(self):
        # Long optional filename in a valid member whose decoded body would fit.
        payload = compress(CSV)
        padded = payload[:3] + b"\x08" + payload[4:10] + b"f" * 5000 + b"\0" + payload[10:]
        response = encoded(padded, step=256)
        with httpx.Client(transport=httpx.MockTransport(lambda req: response)) as client:
            self.assertIsNone(_fetch(client, URL, len, allow_gzip=True, max_bytes=1024))
            self.assertEqual(response.num_bytes_downloaded, 1280)
