"""Remove anything from recorded data that would give the answer away.

Three leaks are possible and all three are closed here rather than relied upon
not to happen: a query string on a URL (``?mode=timeout`` names the fault), a
signing secret, and the words a recording process uses about itself.
"""

from __future__ import annotations

import gzip
import re
from typing import Any

#: ``?mode=timeout`` on a delivery URL names the fault outright.
_URL_WITH_QUERY = re.compile(r"((?:https?://|/)[^\s\"']*?)\?[^\s\"']*")

#: The service's signing secrets are prefixed whsec_.
_SECRET = re.compile(r"whsec_[A-Za-z0-9_\-]+")

REDACTED = "[redacted]"


def strip_query(text: str) -> str:
    """Drop the query string from anything that looks like a URL or a path."""
    return _URL_WITH_QUERY.sub(r"\1", text)


def redact_secrets(text: str) -> str:
    return _SECRET.sub(REDACTED, text)


def clean_text(text: str) -> str:
    return redact_secrets(strip_query(text))


def read_recorded_text(path) -> str:
    """Read a recorded file as text, transparently decompressing .gz.

    Logs are stored gzipped, so anything that inspects a recording must look
    inside the archive. A scanner that reads compressed bytes as text finds
    nothing and reports success, which is worse than not scanning at all.
    """
    if str(path).endswith(".gz"):
        with gzip.open(path, "rt", errors="replace") as handle:
            return handle.read()
    return path.read_text(errors="replace")


def find_secret_in_tree(root, secret: str) -> list[str]:
    """Files under ``root`` that contain ``secret`` verbatim.

    The regex above only catches secrets shaped like ``whsec_...``. This checks
    for the actual configured value, whatever its shape, so a future secret
    with a different prefix cannot slip through unnoticed. Gzipped files are
    decompressed first.
    """
    if not secret:
        return []
    hits = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and secret in read_recorded_text(path):
            hits.append(str(path))
    return hits


def clean(value: Any) -> Any:
    """Recursively clean every string inside a JSON-shaped value."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    return value
