"""Logging estruturado: uma linha JSON por evento, gravada no HD externo."""

import json
import logging
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

LOGGER_NAME = "memoria_ferroviaria"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "nivel": record.levelname,
            "evento": record.getMessage(),
            **getattr(record, "dados", {}),
        }
        if record.exc_info:
            entry["excecao"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


class _QuietFileHandler(logging.FileHandler):
    """Se o HD cair, o log não pode esconder o erro real com um segundo erro."""

    def handleError(self, record: logging.LogRecord) -> None:
        pass

    def close(self) -> None:
        with suppress(OSError):
            super().close()


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def log(event: str, level: int = logging.INFO, **data: object) -> None:
    get_logger().log(level, event, extra={"dados": data})


def configure_file_logging(logs_dir: Path, level: str) -> None:
    close_logging()
    logger = get_logger()
    logger.setLevel(level.upper())
    logger.propagate = False
    name = datetime.now(UTC).strftime("memoria-%Y%m%d.jsonl")
    handler = _QuietFileHandler(logs_dir / name, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)


def close_logging() -> None:
    logger = get_logger()
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
