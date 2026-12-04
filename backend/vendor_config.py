from os import getenv


def vendor_order(variable: str, allowed: tuple[str, ...]) -> tuple[str, ...]:
    names = (part.strip().lower() for part in getenv(variable, "").split(","))
    order = tuple(dict.fromkeys(name for name in names if name))
    if any(name not in allowed for name in order):
        raise ValueError(f"{variable} accepts {', '.join(allowed)}")
    return order
