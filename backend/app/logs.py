"""What the API and the worker have in common about logging. No text of a visitor may reach it."""

import logging
import traceback
from pathlib import Path


def set_up_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # at INFO it logs full URLs, which contain the Cloudflare account id
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # its warnings can carry a database error's message, which can quote a row. The pool's say
    # that the database can't be reached
    logging.getLogger("psycopg").setLevel(logging.ERROR)
    logging.getLogger("psycopg.pool").setLevel(logging.WARNING)


def describe(error: Exception) -> str:
    """Type and place only: the message of a database error can quote the visitor's text."""
    frames = traceback.extract_tb(error.__traceback__)
    places = " > ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames)
    return f"{type(error).__name__} at {places}"
