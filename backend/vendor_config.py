from os import getenv


_LIVE_DEFAULTS = {
    "RICHMAN_EQUITY_VENDORS": ("yfinance", "alpaca", "massive"),
    "RICHMAN_NEWS_VENDORS": ("yfinance", "aihot", "massive"),
    "RICHMAN_CRYPTO_VENDORS": ("coinbase", "yfinance", "okx", "binance", "massive"),
    "RICHMAN_FX_VENDORS": ("frankfurter",),
    "RICHMAN_PREDICTION_VENDORS": ("polymarket",),
}


def demo_data_enabled() -> bool:
    return getenv("RICHMAN_DATA_MODE", "demo") == "demo"


def vendor_order(variable: str, allowed: tuple[str, ...]) -> tuple[str, ...]:
    names = (part.strip().lower() for part in getenv(variable, "").split(","))
    order = tuple(dict.fromkeys(name for name in names if name))
    legacy_crypto = variable == "RICHMAN_CRYPTO_VENDORS" and getenv("RICHMAN_CRYPTO_SOURCES", "").strip()
    if not order and not legacy_crypto and not demo_data_enabled():
        order = _LIVE_DEFAULTS.get(variable, ())
    if any(name not in allowed for name in order):
        raise ValueError(f"{variable} accepts {', '.join(allowed)}")
    return order
