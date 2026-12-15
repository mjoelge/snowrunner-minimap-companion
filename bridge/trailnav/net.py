"""HTTPS for the update check and the satellite map downloads.

The packaged Linux app carries its own OpenSSL, built on Ubuntu, which looks for the system's CA certificates where
Ubuntu keeps them; on Fedora, Arch and others nothing is found there and every HTTPS request fails. So the CA list
from certifi (bundled with the app) is trusted alongside whatever the system provides.
"""
from __future__ import annotations

import ssl
import urllib.request

_context: ssl.SSLContext | None = None


def ssl_context() -> ssl.SSLContext:
    global _context
    if _context is None:
        ctx = ssl.create_default_context()                  # the system's certificates, where they are found
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except (ImportError, OSError, ssl.SSLError):
            pass
        _context = ctx
    return _context


def urlopen(url: str, timeout: float, headers: dict[str, str] | None = None):
    """An open HTTPS response (a context manager with .read())."""
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=timeout,
                                  context=ssl_context())
