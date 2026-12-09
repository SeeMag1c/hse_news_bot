import logging


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # HTTP library request URLs can contain provider credentials or bot tokens.
    for name in ("httpx", "httpcore", "aiohttp", "aiogram.event"):
        logging.getLogger(name).setLevel(logging.WARNING)
