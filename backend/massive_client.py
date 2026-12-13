import json
from collections import deque
from collections.abc import Callable
from time import monotonic
from urllib.parse import urlsplit

from massive import RESTClient
from massive.rest.models.indicators import IndicatorValue
from urllib3 import HTTPResponse, PoolManager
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
    def loads(payload: str | bytes, *, result_type: type[list] | type[dict] = list) -> dict:
        # The SDK treats ValueError during decoding as an empty page.
        try:
            result = json.loads(payload)
        except ValueError:
            raise MassiveUnavailable from None
        if not isinstance(result, dict) or result.get("status") not in ("OK", "DELAYED"):
            raise MassiveUnavailable
        if "results" in result and not isinstance(result["results"], result_type):
            raise MassiveUnavailable
        if result.get("next_url") is None:
            result.pop("next_url", None)
        return result


def indicator_values(response: HTTPResponse) -> list[IndicatorValue]:
    result = _ResponseJSON.loads(response.data, result_type=dict).get("results", {})
    values = result.get("values", [])
    if not isinstance(values, list):
        raise MassiveUnavailable
    return [IndicatorValue.from_dict(row) for row in values if isinstance(row, dict)]


class _RequestPool(PoolManager):
    def __init__(self, pool: PoolManager, ticks: Callable[[], float], request_limit: int) -> None:
        super().__init__(headers=pool.headers, **pool.connection_pool_kw)
        self._ticks = ticks
        self._request_limit = request_limit
        self._started: deque[float] = deque()
        self._paused_until = float("-inf")

    def request(self, method: str, url: str, **kwargs):
        target = urlsplit(url)
        if (target.scheme, target.netloc) != ("https", "api.massive.com"):
            raise MassiveUnavailable
        now = self._ticks()
        while self._started and now - self._started[0] >= REQUEST_WINDOW:
            self._started.popleft()
        if now < self._paused_until or len(self._started) >= self._request_limit:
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


def massive_client(api_key: str, ticks: Callable[[], float] = monotonic, *, request_limit: int = REQUEST_LIMIT) -> RESTClient:
    # Each provider has its own asset-class budget and serializes access to the client.
    sdk = RESTClient(api_key, connect_timeout=3, read_timeout=5, retries=0, custom_json=_ResponseJSON)
    sdk.client = _RequestPool(sdk.client, ticks, request_limit)
    return sdk
