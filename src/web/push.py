"""Web Push: a device that opted in hears when a session needs its owner.

An open tab can chime (``static/js/notify.js``); a closed app cannot.  This
module sends standards-based Web Push, so a phone that subscribed gets a
notification while the app is shut:

* **Encryption.**  RFC 8291 (the ``aes128gcm`` content coding of RFC 8188):
  only the device that made the subscription can read a message.  The push
  service relays bytes it cannot open.
* **Identity.**  RFC 8292 (VAPID): an ES256 token per request, signed with a
  P-256 key pair made on first use and kept in ``data/push_vapid.json``.
* **Devices.**  What each browser posted from ``PushSubscription.toJSON()``,
  kept in ``data/push_subscriptions.json``.
* **The trigger.**  ``notify_needs_you`` sends one alert to every device that
  asked for its kind.  ``note_event`` is the hook the Session Engine relay
  calls (``daemon_client._emit_socketio``); a watcher thread turns those
  pushes into alerts for exactly two things: a permission or question that
  waits, and a turn that ended on a summary only the owner can answer.

Rules that hold everywhere in this file:

* **An endpoint is an address a browser handed over**, so the server would
  post to wherever it is told.  Only ``https`` addresses of the known browser
  push services are accepted (``endpoint_allowed``), checked when a device
  subscribes AND again at every send, and a redirect is never followed.
* **Nothing is sent until a device subscribes**, which takes its owner's tap
  in the browser.  Preference ``push_alerts`` (on unless false) and the
  environment switch ``VIBENODE_PUSH=0`` both stop every send.
* **The relay is never slowed or broken.**  ``note_event`` copies a few
  fields onto a queue and returns: no file is read and nothing is sent on
  the thread that calls it.  Every fault is caught and logged once.
* **The private key is never logged**, and both data files are written
  atomically with owner-only permissions.

Nothing starts at import: ``start(app, socketio)`` starts the watcher.
Tests: ``tests/test_push.py``, ``tests/test_push_crypto.py``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import queue
import re
import struct
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode, urlsplit

log = logging.getLogger("web.push")

ROOT = Path(__file__).resolve().parents[2]
VAPID_PATH = ROOT / "data" / "push_vapid.json"
SUBS_PATH = ROOT / "data" / "push_subscriptions.json"

MAX_SUBSCRIPTIONS = 50
SEND_TIMEOUT_S = 10

# Host endings of the browser push services, with the name shown in the device
# list.  A leading dot means "any host under this name"; without one the host
# is that name itself or a host under it.
PUSH_SERVICES = (
    (".push.apple.com", "Apple"),
    ("fcm.googleapis.com", "Google"),
    ("updates.push.services.mozilla.com", "Mozilla"),
    (".notify.windows.com", "Windows"),
)

# What a device can ask to hear about.  One kind today: a session needs its owner.
KINDS = ("needs",)

# RFC 8291 section 4: one record of 4096 octets holds at most 3993 of plaintext
# (86 of header, 1 of padding delimiter, 16 of authentication tag).
RECORD_SIZE = 4096
MAX_PLAINTEXT = 3993
# The notification itself stays far below that, so every push service takes it.
MAX_PAYLOAD_BYTES = 3000

# A VAPID token may not run longer than 24 hours (RFC 8292 section 2); half of
# that leaves room for a clock that is off.
VAPID_LIFETIME_S = 12 * 3600
# The contact a push service may use for the sender (the token's "sub").  It
# has to be a real https or mailto address: Apple's service refuses a token
# whose contact names localhost.  The project's public page is the neutral one;
# preference ``push_contact`` replaces it.
DEFAULT_CONTACT = "https://github.com/CustomerNode/DevelopNode"

# One alert per (session, tag) in this long, and per session in this long.
DEDUPE_S = 6 * 3600.0
SESSION_GAP_S = 20.0
# An alert the relay caused waits this long and is sent only if the session
# still needs its owner: a prompt answered at the desk within seconds, or a
# turn that a queued message restarts at once, never reaches the phone.
SETTLE_S = 5.0

# Events of the Session Engine relay the watcher reads.
RELAY_EVENTS = frozenset({"session_state", "session_entry", "session_id_remapped"})
# Session types that are the app's own helpers, never the owner's sessions.
HIDDEN_TYPES = frozenset({"planner", "title"})
# Verbs of a final summary that mean "it cannot go on without the owner"
# (shared/handoff_status.py): a decision or approval, and a to-do or blocker.
ALERT_VERBS = frozenset({"decide", "unblock"})

_clock = time.time
_lock = threading.RLock()


# ---------------------------------------------------------------- switches

def _config() -> dict:
    try:
        from .config import get_kanban_config
        return get_kanban_config() or {}
    except Exception:
        return {}


def switched_on() -> bool:
    """The environment switch alone: no file is read, so any thread may ask."""
    return os.environ.get("VIBENODE_PUSH", "1") != "0"


def enabled() -> bool:
    """Alerts may be sent: the environment switch and preference ``push_alerts``."""
    return switched_on() and _config().get("push_alerts", True) is not False


def contact() -> str:
    """The VAPID contact: preference ``push_contact`` when it is a usable
    ``https:`` or ``mailto:`` address, else the neutral default."""
    raw = _config().get("push_contact")
    if isinstance(raw, str):
        raw = raw.strip()
        usable = raw.startswith("https://") or (raw.startswith("mailto:") and "@" in raw)
        if usable and 8 < len(raw) <= 200 and not any(c.isspace() for c in raw):
            return raw
    return DEFAULT_CONTACT


_logged: set = set()


def _log_once(mark: str, message: str, *args) -> None:
    """One warning per ``mark``: a failing device or a fault in the watcher
    must not write a line for every event."""
    if mark in _logged:
        return
    if len(_logged) > 500:
        _logged.clear()
    _logged.add(mark)
    log.warning(message, *args)


# ---------------------------------------------------------------- encoding

_B64URL = re.compile(r"[A-Za-z0-9_-]+")


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64u(text) -> bytes:
    """Decode base64url (padding optional; the plain alphabet is taken too,
    because some browsers still hand keys over in it)."""
    if not isinstance(text, str) or not text or len(text) > 400:
        raise ValueError("not base64url")
    s = text.strip().replace("+", "-").replace("/", "_").rstrip("=")
    if not _B64URL.fullmatch(s):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _short_hash(*parts) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- endpoints

_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")


def _service_of_host(host: str) -> str:
    for ending, name in PUSH_SERVICES:
        if ending.startswith("."):
            if host.endswith(ending):
                return name
        elif host == ending or host.endswith("." + ending):
            return name
    return ""


def _endpoint_host(endpoint) -> str:
    """The host of an acceptable endpoint, or "" when it is refused.

    Accepted: plain ASCII, ``https``, the default port, no user or password
    part, and a host made only of letters, digits, dots and dashes.  That
    last rule is what makes the check on the text and the address the HTTP
    client connects to the same thing.
    """
    if not isinstance(endpoint, str) or not (0 < len(endpoint) <= 2048):
        return ""
    if not endpoint.isascii() or any(c.isspace() or ord(c) < 0x21 or c == "\\" for c in endpoint):
        return ""
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return ""
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return ""
    if port not in (None, 443) or not _HOST.fullmatch(host):
        return ""
    if parts.netloc.lower() not in (host, host + ":443"):
        return ""
    return host


def endpoint_allowed(endpoint) -> bool:
    """True for an ``https`` address of a known browser push service."""
    host = _endpoint_host(endpoint)
    return bool(host and _service_of_host(host))


def service_of(endpoint) -> str:
    """"Apple", "Google", "Mozilla" or "Windows"; "" for a refused address."""
    host = _endpoint_host(endpoint)
    return _service_of_host(host) if host else ""


def device_id_of(endpoint: str) -> str:
    """A short name for one subscription that gives the endpoint away to nobody."""
    return hashlib.sha256(str(endpoint).encode("utf-8", "replace")).hexdigest()[:12]


def device_label(user_agent: str) -> str:
    """A short label for the device list, read from the browser's user agent."""
    ua = user_agent or ""
    if "iPhone" in ua:
        device = "iPhone"
    elif "iPad" in ua:
        device = "iPad"
    elif "Android" in ua:
        device = "Android"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        device = "Mac"
    elif "Windows" in ua:
        device = "Windows"
    elif "CrOS" in ua:
        device = "Chromebook"
    elif "Linux" in ua:
        device = "Linux"
    else:
        device = "Device"
    if "Edg/" in ua or "EdgA/" in ua or "EdgiOS/" in ua:
        browser = "Edge"
    elif "Firefox/" in ua or "FxiOS/" in ua:
        browser = "Firefox"
    elif "Chrome/" in ua or "CriOS/" in ua:
        browser = "Chrome"
    elif "Safari/" in ua:
        browser = "Safari"
    else:
        browser = ""
    return (device + " " + browser).strip()


# ---------------------------------------------------------------- files

def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_private(path, data) -> None:
    """Write JSON atomically, readable by the owner only: a reader sees the
    old file or the new one, never half of either."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- VAPID key

_vapid: dict = {"path": None, "mtime": None, "signer": None, "public": ""}


def _device_key(p256dh: bytes):
    """A device's P-256 public key from its uncompressed point (65 octets)."""
    from cryptography.hazmat.primitives.asymmetric import ec
    if len(p256dh) != 65 or p256dh[0] != 4:
        raise ValueError("not an uncompressed P-256 point")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)


def _public_point(private) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return private.public_key().public_bytes(serialization.Encoding.X962,
                                             serialization.PublicFormat.UncompressedPoint)


def _vapid_pair():
    """``(signing key, public key as base64url)``, made on first use.

    A key file that cannot be read is replaced: without its private half the
    old subscriptions are dead either way, and a device subscribes again the
    next time its page sees the key changed (``static/js/push.js``).
    """
    from cryptography.hazmat.primitives.asymmetric import ec
    with _lock:
        path = Path(VAPID_PATH)
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = None
        if (_vapid["signer"] is not None and mtime is not None
                and _vapid["path"] == str(path) and _vapid["mtime"] == mtime):
            return _vapid["signer"], _vapid["public"]
        signer = None
        if mtime is not None:
            try:
                scalar = _unb64u(_read_json(path, {}).get("private"))
                if len(scalar) != 32:
                    raise ValueError("wrong length")
                signer = ec.derive_private_key(int.from_bytes(scalar, "big"), ec.SECP256R1())
            except Exception:
                log.warning("push: the sender key file could not be read; a new key pair replaces it")
        if signer is None:
            signer = ec.generate_private_key(ec.SECP256R1())
            scalar = signer.private_numbers().private_value.to_bytes(32, "big")
            _write_private(path, {"private": _b64u(scalar),
                                  "public": _b64u(_public_point(signer)),
                                  "created": int(_clock())})
            mtime = path.stat().st_mtime_ns
            log.info("push: sender key pair created")
        _vapid.update(path=str(path), mtime=mtime, signer=signer,
                      public=_b64u(_public_point(signer)))
        return _vapid["signer"], _vapid["public"]


def public_key_b64url() -> str:
    """The sender's public key for ``pushManager.subscribe`` in the browser."""
    return _vapid_pair()[1]


def audience_of(endpoint: str) -> str:
    """The origin of a push address, the token's ``aud``."""
    return "https://" + (_endpoint_host(endpoint) or "")


def vapid_token(audience: str, now: Optional[float] = None) -> str:
    """An ES256 JWT for one push service: ``aud`` its origin, ``exp`` under a
    day away, ``sub`` the contact (RFC 8292 section 2)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    signer, _ = _vapid_pair()
    now = _clock() if now is None else now
    head = _b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = _b64u(json.dumps({"aud": audience, "exp": int(now) + VAPID_LIFETIME_S,
                               "sub": contact()}, separators=(",", ":")).encode())
    signed = (head + "." + claims).encode("ascii")
    r, s = decode_dss_signature(signer.sign(signed, ec.ECDSA(hashes.SHA256())))
    return head + "." + claims + "." + _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def vapid_authorization(endpoint: str, now: Optional[float] = None) -> str:
    """The ``Authorization`` header value: the ``vapid`` scheme with the
    token and the public key that signed it (RFC 8292 section 3)."""
    return "vapid t=" + vapid_token(audience_of(endpoint), now) + ", k=" + public_key_b64url()


# ---------------------------------------------------------------- encryption

def content_keys(shared: bytes, auth: bytes, ua_public: bytes, as_public: bytes, salt: bytes):
    """``(content encryption key, nonce)`` from RFC 8291 section 3.4: the ECDH
    secret and the device's authentication secret are combined, then RFC 8188
    derives the key and nonce from that and the message's salt."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    def hkdf(length, salt_, info, material):
        return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt_, info=info).derive(material)

    ikm = hkdf(32, auth, b"WebPush: info\x00" + ua_public + as_public, shared)
    return (hkdf(16, salt, b"Content-Encoding: aes128gcm\x00", ikm),
            hkdf(12, salt, b"Content-Encoding: nonce\x00", ikm))


def encrypt(plaintext: bytes, p256dh: bytes, auth: bytes, *, salt: Optional[bytes] = None,
            sender_key=None) -> bytes:
    """One ``aes128gcm`` record for the device that owns ``p256dh`` / ``auth``.

    A fresh ECDH key pair and salt are made for every message; ``salt`` and
    ``sender_key`` exist so the RFC's worked example can be reproduced.  The
    key pair is never the VAPID one (RFC 8292 section 3.2 forbids sharing it).
    """
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if len(plaintext) > MAX_PLAINTEXT:
        raise ValueError("push message too large")
    if len(auth) != 16:
        raise ValueError("the authentication secret is 16 octets")
    device = _device_key(p256dh)
    salt = os.urandom(16) if salt is None else salt
    if len(salt) != 16:
        raise ValueError("the salt is 16 octets")
    sender_key = sender_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _public_point(sender_key)
    cek, nonce = content_keys(sender_key.exchange(ec.ECDH(), device), auth, p256dh, as_public, salt)
    # A single record: the plaintext, then the delimiter of a last record.
    sealed = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    return salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public + sealed


# ---------------------------------------------------------------- devices

def subscriptions() -> list:
    """Every stored subscription, as saved."""
    data = _read_json(SUBS_PATH, [])
    if not isinstance(data, list):
        return []
    return [s for s in data if isinstance(s, dict) and isinstance(s.get("endpoint"), str)]


def _kinds(wanted) -> list:
    return [k for k in KINDS if isinstance(wanted, list) and k in wanted]


def subscribe(sub, user_agent: str = "", now: Optional[float] = None):
    """Keep one device's subscription.  Returns ``(record, "")`` or
    ``(None, reason)``.

    ``sub`` is the browser's ``PushSubscription.toJSON()``, optionally with
    ``alert_on`` (the kinds this device wants) and ``replaces`` (the address
    it had before the browser renewed it).  The same address again updates
    its record.  Past the limit the device unused for longest is dropped.
    """
    if not isinstance(sub, dict):
        return None, "bad_request"
    endpoint = sub.get("endpoint")
    if not endpoint_allowed(endpoint):
        return None, "bad_endpoint"
    keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    try:
        p256dh, auth = _unb64u(keys.get("p256dh")), _unb64u(keys.get("auth"))
        if len(auth) != 16:
            raise ValueError("the authentication secret is 16 octets")
        _device_key(p256dh)
    except Exception:
        return None, "bad_keys"
    now = _clock() if now is None else now
    wanted = sub.get("alert_on")
    replaces = sub.get("replaces") if isinstance(sub.get("replaces"), str) else ""
    with _lock:
        subs = subscriptions()
        same = next((s for s in subs if s["endpoint"] == endpoint), None)
        before = same or next((s for s in subs if replaces and s["endpoint"] == replaces), None) or {}
        record = {
            "endpoint": endpoint,
            "keys": {"p256dh": _b64u(p256dh), "auth": _b64u(auth)},
            "device": device_label(user_agent) if user_agent else (before.get("device") or device_label("")),
            "added": before.get("added") or now,
            "last_ok": same.get("last_ok") if same else None,
            "alert_on": _kinds(wanted) if isinstance(wanted, list) else (before.get("alert_on") or list(KINDS)),
        }
        subs = [s for s in subs if s["endpoint"] not in (endpoint, replaces)]
        subs.append(record)
        if len(subs) > MAX_SUBSCRIPTIONS:
            subs.sort(key=lambda s: s.get("last_ok") or s.get("added") or 0)
            subs = subs[-MAX_SUBSCRIPTIONS:]
        _write_private(SUBS_PATH, subs)
    return record, ""


def unsubscribe(endpoint: str = "", device_id: str = "") -> bool:
    """Forget a device, named by its address or by its id from ``devices()``."""
    with _lock:
        subs = subscriptions()
        keep = [s for s in subs
                if not ((endpoint and s["endpoint"] == endpoint)
                        or (device_id and device_id_of(s["endpoint"]) == device_id))]
        if len(keep) == len(subs):
            return False
        _write_private(SUBS_PATH, keep)
        return True


def find(endpoint: str) -> Optional[dict]:
    """The stored subscription with this address, or None."""
    return next((s for s in subscriptions() if s["endpoint"] == endpoint), None)


def devices() -> list:
    """The device list for the app: labels and times, never a key or an
    address (an address is all it takes to send that device a message)."""
    return [{"id": device_id_of(s["endpoint"]),
             "device": s.get("device") or "Device",
             "service": service_of(s["endpoint"]),
             "added": s.get("added"),
             "last_ok": s.get("last_ok"),
             "alert_on": [k for k in (s.get("alert_on") or []) if k in KINDS]}
            for s in subscriptions()]


def _mark_delivered(endpoint: str, now: float) -> None:
    with _lock:
        subs = subscriptions()
        for s in subs:
            if s["endpoint"] == endpoint:
                # A device alerted many times an hour is not a write each time.
                if s.get("last_ok") and now - s["last_ok"] < 60:
                    return
                s["last_ok"] = now
                _write_private(SUBS_PATH, subs)
                return


# ---------------------------------------------------------------- sending

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A push service answers the request it was sent.  A redirect would send
    the message to an address nobody checked, so it is an error."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(request, timeout: float) -> int:
    """POST one request and return the HTTP status.  The one place that
    touches the network; the tests replace it."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(response.status)
    except urllib.error.HTTPError as e:
        return int(e.code)


def _topic(tag) -> str:
    """The ``Topic`` header for a tag: a push service keeps only the newest
    undelivered message of a topic (RFC 8030 section 5.4; at most 32
    characters of the base64url alphabet)."""
    return _b64u(hashlib.sha256(str(tag).encode("utf-8", "replace")).digest())[:32] if tag else ""


def build_payload(title, body, url="/", sid="", tag="", project="", actions=None) -> dict:
    """What the service worker shows: ``{title, body, tag, url, sid}``, plus
    ``project`` (the session's project, so the page can switch to it) and up
    to two ``actions``.  Trimmed until it is under ``MAX_PAYLOAD_BYTES``."""
    payload = {
        "title": " ".join(str(title or "").split())[:80] or "DevelopNode",
        "body": " ".join(str(body or "").split())[:300],
        "tag": str(tag or "")[:120],
        "url": str(url or "/")[:600],
        "sid": str(sid or "")[:120],
    }
    if project:
        payload["project"] = str(project)[:300]
    picked = []
    for a in actions if isinstance(actions, (list, tuple)) else ():
        if isinstance(a, dict) and a.get("action") and a.get("title"):
            picked.append({"action": str(a["action"])[:40], "title": str(a["title"])[:40]})
    if picked:
        payload["actions"] = picked[:2]
    while len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        if len(payload["body"]) > 40:
            payload["body"] = payload["body"][:len(payload["body"]) // 2]
        elif "actions" in payload:
            del payload["actions"]
        elif "project" in payload:
            del payload["project"]
        else:
            payload["title"], payload["url"] = payload["title"][:40], "/"
            break
    return payload


def send(subscription: dict, payload: dict, ttl: int = 3600, urgency: str = "high",
         topic: str = "") -> bool:
    """Encrypt ``payload`` for one device and POST it to its push service.

    True when the service took it.  A 404 or 410 means the subscription is
    gone, and it is removed.  Any other failure is logged once per device.
    Never raises.
    """
    endpoint = subscription.get("endpoint") if isinstance(subscription, dict) else None
    mark = "send:" + device_id_of(endpoint or "")
    try:
        # Checked again here: the stored file is not proof of where it points.
        if not endpoint_allowed(endpoint):
            _log_once(mark, "push: a stored subscription does not point at a browser push service; not sent")
            return False
        keys = subscription.get("keys") or {}
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        body = encrypt(text, _unb64u(keys.get("p256dh")), _unb64u(keys.get("auth")))
        headers = {
            "TTL": str(max(0, int(ttl))),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "Urgency": urgency if urgency in ("very-low", "low", "normal", "high") else "normal",
            "Authorization": vapid_authorization(endpoint),
        }
        if topic:
            headers["Topic"] = topic
        request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        status = _open(request, SEND_TIMEOUT_S)
    except Exception as e:
        _log_once(mark, "push: could not send to a device on %s: %s", service_of(endpoint) or "?", type(e).__name__)
        return False
    if 200 <= status < 300:
        _logged.discard(mark)
        try:
            _mark_delivered(endpoint, _clock())
        except Exception:
            pass
        return True
    if status in (404, 410):
        try:
            unsubscribe(endpoint=endpoint)
        except Exception:
            pass
        log.info("push: a device on %s is no longer subscribed (HTTP %s); removed",
                 service_of(endpoint), status)
        return False
    _log_once(mark, "push: %s refused a message (HTTP %s)", service_of(endpoint), status)
    return False


_send_q: "queue.Queue" = queue.Queue()
_sender: Optional[threading.Thread] = None


def _send_loop() -> None:
    while True:
        fn, args = _send_q.get()
        try:
            fn(*args)
        except Exception as e:
            _log_once("send-loop", "push: sending failed: %s", type(e).__name__)


def _submit(fn, *args) -> None:
    """Run ``fn`` on the sending thread, started the first time it is needed:
    a push service that is slow to answer never holds a caller."""
    global _sender
    with _lock:
        if _sender is None or not _sender.is_alive():
            _sender = threading.Thread(target=_send_loop, daemon=True, name="push-send")
            _sender.start()
    _send_q.put((fn, args))


# ---------------------------------------------------------------- the trigger

_claim_lock = threading.Lock()
_sent_at: dict = {}     # (session id, tag) -> when its alert was accepted
_last_for: dict = {}    # session id -> when its newest alert was accepted


def _wait_for(sid: str, now: float) -> float:
    """Seconds until this session may alert again; 0 when it may now."""
    last = _last_for.get(sid)
    return max(0.0, SESSION_GAP_S - (now - last)) if last is not None else 0.0


def _offer(sid, title, body, url, tag=None, kind="needs", project="", actions=None) -> str:
    """Queue one alert.  ``"queued"``, or why not: ``"off"``, ``"duplicate"``
    (this session and tag alerted in the last 6 hours) or ``"too_soon"``
    (this session alerted in the last 20 seconds).  Memory only: no file is
    read here, so any thread may call it."""
    if not switched_on():
        return "off"
    sid = str(sid or "")
    tag = str(tag or "") or _short_hash(title, body)
    now = _clock()
    with _claim_lock:
        for key in [k for k, at in _sent_at.items() if now - at >= DEDUPE_S]:
            del _sent_at[key]
        for key in [k for k, at in _last_for.items() if now - at >= DEDUPE_S]:
            del _last_for[key]
        if (sid, tag) in _sent_at:
            return "duplicate"
        if _wait_for(sid, now) > 0:
            return "too_soon"
        _sent_at[(sid, tag)] = now
        _last_for[sid] = now
    # The notification's own tag is per session, so on the device a newer
    # alert for a session takes the place of its older one.
    payload = build_payload(title, body, url, sid=sid, tag=("s-" + sid) if sid else "",
                            project=project, actions=actions)
    _submit(_deliver, sid, tag, kind, payload, now)
    return "queued"


def _deliver(sid: str, tag: str, kind: str, payload: dict, claimed_at: float) -> int:
    """On the sending thread: the devices that asked for ``kind`` each get
    the message.  Returns how many took it."""
    targets = [s for s in subscriptions() if kind in (s.get("alert_on") or [])] if enabled() else []
    if not targets:
        # Nobody was told, so nothing was used up: an alert for the same
        # thing still goes out once a device subscribes.
        with _claim_lock:
            if _sent_at.get((sid, tag)) == claimed_at:
                del _sent_at[(sid, tag)]
            if _last_for.get(sid) == claimed_at:
                del _last_for[sid]
        return 0
    topic = _topic(payload.get("tag"))
    return sum(1 for s in targets if send(s, payload, topic=topic))


def notify_needs_you(sid, title, body, url, tag=None, kind="needs", project="", actions=None) -> bool:
    """Tell every device that asked for ``kind`` that a session needs its owner.

    ``title`` is the session's name, ``body`` the question, ``url`` the
    address that opens the session.  Sent on a worker thread, so the caller
    never waits.  At most one alert per ``(sid, tag)`` in 6 hours and one per
    session in 20 seconds.  True when the alert was accepted.  Never raises.
    """
    try:
        return _offer(sid, title, body, url, tag=tag, kind=kind, project=project,
                      actions=actions) == "queued"
    except Exception as e:
        _log_once("notify", "push: an alert could not be queued: %s", type(e).__name__)
        return False


def session_url(sid: str, project: str = "") -> str:
    """The address that opens a session: ``?chat=<id>``, as the app writes it
    itself.  ``push_project`` names the session's project for a cold start
    (the page reads it once and removes it, ``static/js/push.js``)."""
    query = {"chat": sid}
    if project:
        query["push_project"] = project
    return "/?" + urlencode(query)


def sample_payload() -> dict:
    """The notification ``POST /api/push/test`` sends."""
    return build_payload("DevelopNode", "Alerts are on for this device.", "/", tag="vn-test")


# ---------------------------------------------------------------- the watcher

def _asks(tool: str, tool_input) -> str:
    """One line for a waiting permission or question."""
    detail = ""
    if isinstance(tool_input, dict):
        questions = tool_input.get("questions")
        if isinstance(questions, list) and questions and isinstance(questions[0], dict):
            asked = questions[0].get("question")
            if isinstance(asked, str) and asked.strip():
                return asked.strip()
        for field in ("command", "file_path", "path", "url", "description", "query", "prompt"):
            value = tool_input.get(field)
            if isinstance(value, str) and value.strip():
                detail = value.strip()
                break
    if not tool:
        return "Waiting for your answer"
    return ("Asks to use " + tool + ": " + detail) if detail else ("Asks to use " + tool)


def _digest_event(event_name: str, data: dict):
    """The few fields the watcher needs from one relay event, or None.
    Runs on the relay's thread: copies only, no file and no parsing."""
    sid = data.get("session_id")
    if event_name == "session_entry":
        entry = data.get("entry")
        if not sid or not isinstance(entry, dict):
            return None
        kind = entry.get("kind")
        if kind == "asst":
            text = entry.get("text")
            return ("said", sid, text if isinstance(text, str) and "handoff" in text else "")
        if kind in ("user", "tool_use", "sent_back"):
            return ("moved", sid)
        return None
    if event_name == "session_state":
        if not sid:
            return None
        perm = data.get("permission") if isinstance(data.get("permission"), dict) else {}
        return ("state", sid, {
            "state": data.get("state") or "",
            "name": data.get("name") or "",
            "cwd": data.get("cwd") or "",
            "type": data.get("session_type") or "",
            "tool": perm.get("tool_name") or "",
            "input": perm.get("tool_input"),
            "retrying": bool(data.get("retry_at")),
            "reports_to_parent": bool(data.get("parent_session_id") and data.get("auto_report_on_idle")),
        })
    if event_name == "session_id_remapped":
        old, new = data.get("old_id"), data.get("new_id")
        return ("remap", old, new) if old and new else None
    return None


_events: "queue.Queue" = queue.Queue(maxsize=5000)
_running = False
_watch_thread: Optional[threading.Thread] = None


def note_event(event_name, data) -> None:
    """The relay's hook (``daemon_client._emit_socketio``).

    Copies a few fields of the event onto a queue and returns.  It reads no
    file, sends nothing and never raises: the relay's thread also answers
    every request the web server makes of the Session Engine.  A full queue
    loses an alert, never time.
    """
    if not _running or event_name not in RELAY_EVENTS or not isinstance(data, dict):
        return
    try:
        item = _digest_event(event_name, data)
        if item is not None:
            _events.put_nowait(item)
    except Exception:
        pass


def _title_of(sid: str, info: dict) -> str:
    """The session's name as the sidebar shows it: the saved name, else the
    engine's, else the project folder."""
    cwd = info.get("cwd") or ""
    try:
        if cwd:
            from shared.paths import encode_cwd
            from shared.session_names import load_names_at, names_path
            from . import config as _cfg
            name = load_names_at(names_path(_cfg._CLAUDE_PROJECTS / encode_cwd(cwd))).get(sid)
            if isinstance(name, str) and name.strip():
                return name.strip()
    except Exception:
        pass
    name = str(info.get("name") or "").strip()
    return name or (Path(cwd).name if cwd else "") or "DevelopNode"


def _is_helper_folder(cwd: str) -> bool:
    """The hidden folder the app's own helper sessions run in (naming a
    session, planning): never the owner's work."""
    return cwd.replace("\\", "/").rstrip("/").endswith("/.claude/_system")


def _project_of(info: dict) -> str:
    cwd = info.get("cwd") or ""
    if not cwd:
        return ""
    try:
        from shared.paths import encode_cwd
        return encode_cwd(cwd)
    except Exception:
        return ""


def _card_ask(text: str):
    """``(key, line)`` when a final message ends on a summary only the owner
    can answer (a decision, an approval, a to-do, a blocker); else None."""
    from shared import handoff_status
    card = handoff_status.last_card(text)
    if card is None or handoff_status.verb_from_card(card) not in ALERT_VERBS:
        return None
    line = handoff_status.card_line(card) or str(card.get("title") or "")
    return "card:" + _short_hash(card.get("type"), card.get("title"), line), line or "Needs you"


class Watcher:
    """Turns relay events into alerts.  One thread owns it; the tests drive
    it directly with their own clock.

    An alert is sent for a session only after this process saw it working: a
    web server that starts while a session has been waiting for hours says
    nothing about it.  Each alert first waits ``SETTLE_S`` and is dropped if
    the session moved on meanwhile.  One that comes too soon after the
    session's last alert waits for the gap to pass; it is never thrown away,
    because the session may be stuck on exactly that question.
    """

    MAX_SESSIONS = 2000

    def __init__(self, offer=None, clock=None, title_of=None):
        self._offer = offer or _offer
        self._clock = clock or (lambda: _clock())
        self._title_of = title_of or _title_of
        self.sessions: dict = {}    # sid -> {"state", "busy", "said", "info"}
        self.pending: dict = {}     # sid -> {"due", "state", "key", "body"}

    def _session(self, sid: str) -> dict:
        s = self.sessions.get(sid)
        if s is None:
            if len(self.sessions) >= self.MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)), None)
            s = self.sessions[sid] = {"state": "", "busy": False, "said": "", "info": {}}
        return s

    def handle(self, item) -> None:
        what, sid = item[0], item[1]
        if what == "said":
            self._session(sid)["said"] = item[2]
        elif what == "moved":
            # A tool call, the owner's message or a summary that was sent
            # back: whatever was said before is not the final message.
            if sid in self.sessions:
                self.sessions[sid]["said"] = ""
        elif what == "remap":
            new = item[2]
            if sid in self.sessions:
                self.sessions[new] = self.sessions.pop(sid)
            if sid in self.pending:
                self.pending[new] = self.pending.pop(sid)
        elif what == "state":
            self._state(sid, item[2])

    def _state(self, sid: str, info: dict) -> None:
        state = info.get("state")
        if info.get("type") in HIDDEN_TYPES or _is_helper_folder(info.get("cwd") or ""):
            return
        if state == "stopped":
            self.sessions.pop(sid, None)
            self.pending.pop(sid, None)
            return
        s = self._session(sid)
        before, s["state"], s["info"] = s["state"], state, info
        if state in ("working", "starting"):
            if before not in ("working", "starting", "waiting"):
                s["said"] = ""              # a new turn: nothing said in it yet
            s["busy"] = True
            self.pending.pop(sid, None)     # it goes on by itself
        elif state == "waiting":
            s["busy"] = True
            body = _asks(info.get("tool") or "", info.get("input"))
            self._schedule(sid, "waiting", "ask:" + _short_hash(info.get("tool"), body), body)
        elif state == "idle":
            was_busy, s["busy"] = s["busy"], False
            if not was_busy:
                return                      # the engine repeats "idle"; the first one decided
            self.pending.pop(sid, None)
            if info.get("retrying") or info.get("reports_to_parent") or not s["said"]:
                return                      # it continues by itself, or its parent session hears
            ask = _card_ask(s["said"])
            if ask:
                self._schedule(sid, "idle", ask[0], ask[1])

    def _schedule(self, sid: str, state: str, key: str, body: str) -> None:
        waiting = self.pending.get(sid)
        if waiting and waiting["key"] == key and waiting["state"] == state:
            return      # the engine repeats a state; the first sighting set the time
        self.pending[sid] = {"due": self._clock() + SETTLE_S, "state": state, "key": key, "body": body}

    def next_due(self) -> Optional[float]:
        return min((p["due"] for p in self.pending.values()), default=None)

    def fire_due(self) -> None:
        now = self._clock()
        for sid, p in list(self.pending.items()):
            if p["due"] > now:
                continue
            s = self.sessions.get(sid)
            if s is None or s["state"] != p["state"]:
                self.pending.pop(sid, None)     # it moved on while the alert waited
                continue
            project = _project_of(s["info"])
            result = self._offer(sid, self._title_of(sid, s["info"]), p["body"],
                                 session_url(sid, project), tag=p["key"], project=project)
            if result == "too_soon":
                p["due"] = now + max(_wait_for(sid, now), 1.0)
            else:
                self.pending.pop(sid, None)


def _watch_loop(watcher: Watcher) -> None:
    while _running:
        due = watcher.next_due()
        wait = 1.0 if due is None else min(1.0, max(0.05, due - _clock()))
        try:
            item = _events.get(timeout=wait)
        except queue.Empty:
            item = None
        try:
            if item is not None:
                watcher.handle(item)
            watcher.fire_due()
        except Exception as e:
            _log_once("watch", "push: the watcher skipped an event: %s", type(e).__name__)


def stop() -> None:
    """Let the watcher thread end at its next pass (within a second)."""
    global _running
    _running = False


def start(app=None, socketio=None) -> None:
    """Start the watcher thread, once.  Called by the web server, never by a
    test app.  Does nothing under ``VIBENODE_PUSH=0``."""
    global _running, _watch_thread
    if not switched_on():
        return
    with _lock:
        if _watch_thread is not None and _watch_thread.is_alive():
            return
        _running = True
        _watch_thread = threading.Thread(target=_watch_loop, args=(Watcher(),), daemon=True,
                                         name="push-watch")
        _watch_thread.start()
