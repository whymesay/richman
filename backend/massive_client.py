import json
from collections import deque
from collections.abc import Callable
from time import monotonic

from massive import RESTClient
from urllib3 import PoolManager
from urllib3.exceptions import InvalidHeader
from urllib3.util import Retry


REQUEST_WINDOW = 60
REQUEST_LIMIT = 4


class MassiveRateLimited(Exception):
    pass


class MassiveAccessDenied(Exception):
    def __init__(self, status: int) -> None:
        self.status = status


class MassiveUnavailable(Exception):
    pass


class _ResponseJSON:
    @staticmethod
    def loads(payload: str) -> dict:
        # The SDK treats ValueError during decoding as an empty page.
        try:
            result = json.loads(payload)
        except ValueError:
            raise MassiveUnavailable from None
        if not isinstance(result, dict) or result.get("status") not in ("OK", "DELAYED"):
            raise MassiveUnavailable
        if not isinstance(result.get("results", []), list):
            raise MassiveUnavailable
        if result.get("next_url") is None:
            result.pop("next_url", None)
        return result


class _RequestPool(PoolManager):
    def __init__(self, pool: PoolManager, ticks: Callable[[], float]) -> None:
        super().__init__(headers=pool.headers, **pool.connection_pool_kw)
        self._ticks = ticks
        self._started: deque[float] = deque()
        self._paused_until = float("-inf")

    def request(self, method: str, url: str, **kwargs):
        now = self._ticks()
        while self._started and now - self._started[0] >= REQUEST_WINDOW:
            self._started.popleft()
        if now < self._paused_until or len(self._started) >= REQUEST_LIMIT:
            raise MassiveRateLimited

        # Count each HTTP attempt, including SDK pagination, before the request leaves the process.
        self._started.append(now)
        response = super().request(method, url, **kwargs, retries=False, redirect=False)
        if response.status in (401, 403, 451):
            raise MassiveAccessDenied(response.status)
        if response.status == 429:
            try:
                retry_after = Retry().get_retry_after(response)
            except InvalidHeader:
                retry_after = None
            self._paused_until = self._ticks() + max(REQUEST_WINDOW, retry_after or 0)
            raise MassiveRateLimited
        if response.status != 200:
            raise MassiveUnavailable
        return response


def massive_client(api_key: str, ticks: Callable[[], float] = monotonic) -> RESTClient:
    # Each provider has its own asset-class budget and serializes access to the client.
    sdk = RESTClient(api_key, connect_timeout=3, read_timeout=5, retries=0, custom_json=_ResponseJSON)
    sdk.client = _RequestPool(sdk.client, ticks)
    return sdk
