"""A button only a person presses: the request has to come from the app's own page.

Three things together say "the page": the caller is the owner
(``mobile_auth.request_is_owner``), the request carries a same-site ``Origin``,
and it carries the header the page sends with that button's name.  A tool call
that names the header is refused to every session (``src/engine/tool_guards``).

This is a guard at the operation, not isolation.  Sessions run as the same
account as the web server and reach it over loopback, so a process that sets
out to forge the header and the Origin can.  What the check removes is the
plain path: a request made by hand, a script, or a page of another site.
"""

from __future__ import annotations

from urllib.parse import urlparse

from flask import request

HEADER = "X-VN-Human"

# The buttons that use this check, by the value the page sends.
COMPLETE = "complete"


def from_the_page(button: str) -> bool:
    """Did the app's own page send this request, for this button?"""
    if not button or request.headers.get(HEADER) != button:
        return False
    origin = request.headers.get("Origin") or ""
    if not origin or urlparse(origin).netloc != (request.host or ""):
        return False
    try:
        from .mobile_auth import request_is_owner
        return bool(request_is_owner())
    except Exception:   # noqa: BLE001 - a check that cannot run never says "the person"
        return False
