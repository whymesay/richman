"""Per-installation data source order. Explicit deployment settings always win."""

from os import getenv
from threading import Lock

from .crypto import CRYPTO_VENDORS, VENDORS_BY_QUOTE
from .exchange_rates import FX_VENDORS
from .market_vendors import EQUITY_VENDORS, NEWS_VENDORS
from .polymarket import PREDICTION_VENDORS
from .research_sources import FILING_VENDORS, MACRO_VENDORS
from .research_store import ResearchConflict, ResearchStore
from .vendor_config import demo_data_enabled, vendor_order


_OPTIONS = {
    "equity": ("RICHMAN_EQUITY_VENDORS", EQUITY_VENDORS),
    "news": ("RICHMAN_NEWS_VENDORS", NEWS_VENDORS),
    "cryptoUsd": ("RICHMAN_CRYPTO_VENDORS", VENDORS_BY_QUOTE["USD"]),
    "cryptoUsdt": ("RICHMAN_CRYPTO_VENDORS", VENDORS_BY_QUOTE["USDT"]),
    "fx": ("RICHMAN_FX_VENDORS", FX_VENDORS),
    "macro": ("RICHMAN_MACRO_VENDORS", MACRO_VENDORS),
    "filings": ("RICHMAN_FILINGS_VENDORS", FILING_VENDORS),
    "prediction": ("RICHMAN_PREDICTION_VENDORS", PREDICTION_VENDORS),
}


class FeedPreferences:
    def __init__(self, store: ResearchStore):
        self._store = store
        self._lock = Lock()
        self.choices = {
            name: list(options) for name, (variable, options) in _OPTIONS.items()
            if not (demo_data_enabled() or store.read_only or getenv(variable, "").strip()
                    or (variable == "RICHMAN_CRYPTO_VENDORS" and getenv("RICHMAN_CRYPTO_SOURCES", "").strip()))
        }
        self.orders = {}
        if self.choices and (store.path is None or store.path.exists()):
            self._reload()

    def _reload(self) -> None:
        self.orders = {name: tuple(order) for name, order in self._store.feed_preferences().items()
                       if name in self.choices and self.valid(name, order)}

    def valid(self, name: str, order: list[str]) -> bool:
        return bool(order) and len(order) == len(set(order)) and set(order).issubset(self.choices.get(name, ()))

    def save(self, name: str, order: list[str] | None, previous: list[str] | None) -> None:
        with self._lock:
            if name not in self.choices:
                raise ResearchConflict("feed_order_locked")
            if order is not None and not self.valid(name, order):
                raise ValueError("invalid_feed_order")
            try:
                self._store.save_feed_preference(name, order, previous)
            finally:
                # Replace the entire dictionary so concurrent reads see one coherent plan.
                self._reload()

    def market_orders(self) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        orders = self.orders
        crypto = ()
        if "cryptoUsd" in orders or "cryptoUsdt" in orders:
            defaults = vendor_order("RICHMAN_CRYPTO_VENDORS", CRYPTO_VENDORS)
            crypto = tuple(source for name in ("cryptoUsd", "cryptoUsdt")
                           for source in orders.get(name, defaults) if source in self.choices[name])
        return orders.get("equity", ()), orders.get("news", ()), crypto
