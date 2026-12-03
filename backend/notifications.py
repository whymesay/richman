import logging
from os import getenv

from apprise import Apprise, AppriseResultStatus


logger = logging.getLogger("uvicorn.error.richman.notifications")


def brief_notifier_from_env() -> Apprise | None:
    return notifier_from_env("RICHMAN_BRIEF_NOTIFICATION_URLS")


def notifier_from_env(variable: str) -> Apprise | None:
    urls = getenv(variable, "").split()
    if not urls:
        return None

    # Apprise plugins can include raw credentials in their diagnostic logs.
    logging.getLogger("apprise").disabled = True
    notifier = Apprise()
    for position, url in enumerate(urls, start=1):
        if not notifier.add([url]):
            logger.warning("Invalid brief notification URL at position %d", position)
    return notifier if notifier else None


async def notify_brief(notifier: Apprise, instrument_id: str) -> None:
    with await notifier.async_notify(body=f"Richman 的 {instrument_id} 解读已生成。", timeout=10) as result:
        if len(result) == 0:
            logger.warning("Brief notification dispatch %s", result.status.name)
        for delivery in result:
            attempts = delivery.attempts
            status = attempts[-1].status if attempts else delivery.status
            level = logging.INFO if status == AppriseResultStatus.SUCCESS else logging.WARNING
            logger.log(level, "Brief notification %s %s", delivery.name, status.name)
