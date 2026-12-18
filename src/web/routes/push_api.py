"""Web Push routes: the sender key, a device's subscription, the device list,
a test alert, and the service worker served from the site root.

The work is in ``src/web/push.py``.  Every route that changes or reveals the
device list, or sends, carries ``@local_only`` (the owner: this machine or the
owner's devices through Mobile Command): a page from another site must never
be able to add its own push address and receive the owner's alerts.  The
sender's public key is public by design and is open to any client.

``GET /sw.js`` lives at the root on purpose: a service worker controls only
pages under the folder it is served from, and the app's pages are at ``/``.
"""

from __future__ import annotations

import time
from pathlib import Path

from flask import Blueprint, Response, jsonify, request

from .. import push
from ..mobile_auth import local_only

bp = Blueprint("push_api", __name__)

SW_PATH = Path(__file__).resolve().parents[1] / "static" / "sw.js"

# One test alert per device in this long: the button is a check, not a pager.
TEST_GAP_S = 5.0
_tested_at: dict = {}


def _off():
    return jsonify(ok=False, error="push_off", enabled=False), 409


@bp.route("/api/push/key", methods=["GET"])
def api_push_key():
    """The sender's public key for ``pushManager.subscribe`` and whether
    alerts may be sent at all."""
    if not push.switched_on():
        return jsonify(ok=True, key="", enabled=False)
    try:
        key = push.public_key_b64url()
    except Exception as e:
        return jsonify(ok=False, error="key_unavailable", detail=type(e).__name__), 500
    return jsonify(ok=True, key=key, enabled=push.enabled())


@bp.route("/api/push/subscribe", methods=["POST"])
@local_only
def api_push_subscribe():
    """Keep this device's subscription.  Body: ``PushSubscription.toJSON()``
    plus optional ``alert_on`` (list of kinds) and ``replaces`` (the address
    the browser renewed)."""
    if not push.switched_on():
        return _off()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="bad_request"), 400
    record, reason = push.subscribe(data, request.headers.get("User-Agent", ""))
    if record is None:
        return jsonify(ok=False, error=reason), 400
    return jsonify(ok=True, id=push.device_id_of(record["endpoint"]),
                   device=record["device"], alert_on=record["alert_on"],
                   enabled=push.enabled())


@bp.route("/api/push/unsubscribe", methods=["POST"])
@local_only
def api_push_unsubscribe():
    """Forget a device.  Body: ``{endpoint}`` (the device itself) or
    ``{id}`` (an id from the device list)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="bad_request"), 400
    endpoint = data.get("endpoint") if isinstance(data.get("endpoint"), str) else ""
    device_id = data.get("id") if isinstance(data.get("id"), str) else ""
    if not endpoint and not device_id:
        return jsonify(ok=False, error="bad_request"), 400
    return jsonify(ok=True, removed=push.unsubscribe(endpoint=endpoint, device_id=device_id))


@bp.route("/api/push/devices", methods=["GET"])
@local_only
def api_push_devices():
    """The subscribed devices: labels, service and times only, never a key
    or an address."""
    return jsonify(ok=True, devices=push.devices(), enabled=push.enabled())


@bp.route("/api/push/test", methods=["POST"])
@local_only
def api_push_test():
    """Send one test alert to the calling device only.  Body: ``{endpoint}``,
    which must be a device already subscribed."""
    if not push.enabled():
        return _off()
    data = request.get_json(silent=True)
    endpoint = data.get("endpoint") if isinstance(data, dict) else None
    sub = push.find(endpoint) if isinstance(endpoint, str) and endpoint else None
    if sub is None:
        return jsonify(ok=False, error="not_subscribed"), 404
    now = time.monotonic()
    mark = push.device_id_of(endpoint)
    if now - _tested_at.get(mark, -TEST_GAP_S) < TEST_GAP_S:
        return jsonify(ok=False, error="too_soon"), 429
    _tested_at[mark] = now
    sent = push.send(sub, push.sample_payload(), ttl=600, urgency="high")
    if not sent:
        return jsonify(ok=False, error="send_failed",
                       subscribed=push.find(endpoint) is not None), 502
    return jsonify(ok=True, sent=True)


@bp.route("/sw.js", methods=["GET"])
def service_worker():
    """The push-only service worker, served from the root so its scope can
    cover the app's pages."""
    try:
        text = SW_PATH.read_text(encoding="utf-8")
    except OSError:
        return Response("not found", status=404, mimetype="text/plain")
    resp = Response(text, mimetype="text/javascript")
    resp.headers["Content-Type"] = "text/javascript; charset=utf-8"
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp
