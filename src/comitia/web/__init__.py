"""The page: ``comitia ui`` serves it on loopback, for the person at the keyboard.

The transport follows crossby's own browser UI: a dependency-free standard
library server, a fresh access token per start, and ``Host`` and ``Origin``
checks that keep any other page from driving it.
"""

from __future__ import annotations

from comitia.web.server import UIServer, serve
from comitia.web.service import ApiError, Service

__all__ = ["ApiError", "Service", "UIServer", "serve"]
