import logging
from logging.config import dictConfig


class StripTransportTrace(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.exc_info = None
        record.exc_text = None
        return True


def configure_logging(level: str, *, production: bool = False) -> None:
    """Configure concise stdout logging without request bodies or credentials."""
    dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "security": {"format": "%(message)s"},
                "default": {
                    "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
                }
            },
            "handlers": {
                "security_console": {
                    "class": "logging.StreamHandler",
                    "formatter": "security",
                    "stream": "ext://sys.stdout",
                },
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "default",
                    "stream": "ext://sys.stdout",
                }
            },
            "loggers": {
                "takt.security": {
                    "handlers": ["security_console"], "level": "INFO", "propagate": False,
                },
            },
            "root": {"handlers": ["console"], "level": level},
        }
    )
    if production:
        logging.getLogger("uvicorn.error").addFilter(StripTransportTrace())

