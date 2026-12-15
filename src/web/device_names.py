"""The device a message came from, named the way the user calls it.

The "Sent from <device> at <time>" stamp on each message used to say only
"Mobile" or "PC", and every device reaching VibeNode over Tailscale read as
"Mobile", a laptop included. This names the actual device instead:

- A message through ``tailscale serve`` carries the sender's tailnet address
  in X-Forwarded-For; ``tailscale status --json`` maps it to a host name.
- A message from this machine's own window has no such address and is named
  after this machine.
- Host names read as people say them: "iphone181" is "iPhone", "ipad161" is
  "iPad", anything else is the host name with a capital first letter. The
  user's own names win: ``~/.claude/gui_device_names.json`` maps a host name
  (lower case) to a label, e.g. {"my-laptop-01": "Work Laptop"}.

Any failure gives "", and the caller falls back to "Mobile" / "PC".
"""

from __future__ import annotations

import json
import socket
import subprocess
import threading
import time

from shared.paths import claude_home

_TTL_S = 300
_lock = threading.Lock()
_cache: dict = {"at": float("-inf"), "ips": {}}

_KNOWN_PREFIXES = (("iphone", "iPhone"), ("ipad", "iPad"))


def names_file():
    return claude_home() / "gui_device_names.json"


def _overrides() -> dict:
    try:
        data = json.loads(names_file().read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k).strip().lower(): str(v).strip() for k, v in data.items() if str(v).strip()}


def _host_of(peer: dict) -> str:
    # iOS devices report HostName "localhost"; the DNS name holds the real one.
    dns = (peer.get("DNSName") or "").split(".")[0]
    return dns or (peer.get("HostName") or "")


def _tailnet_hosts() -> dict:
    """Tailnet address -> host name, refreshed every few minutes."""
    now = time.monotonic()
    with _lock:
        if now - _cache["at"] < _TTL_S:
            return _cache["ips"]
    ips: dict = {}
    try:
        out = subprocess.run(["tailscale", "status", "--json"],
                             capture_output=True, text=True, timeout=3)
        status = json.loads(out.stdout or "{}")
        peers = [status.get("Self") or {}] + list((status.get("Peer") or {}).values())
        for peer in peers:
            host = _host_of(peer)
            for ip in peer.get("TailscaleIPs") or []:
                if host:
                    ips[ip] = host
    except Exception:
        ips = {}
    with _lock:
        _cache["at"] = now
        _cache["ips"] = ips
    return ips


def friendly(host: str) -> str:
    """A host name as the user would say it."""
    host = (host or "").strip()
    low = host.lower()
    if not low:
        return ""
    names = _overrides()
    if low in names:
        return names[low]
    for prefix, label in _KNOWN_PREFIXES:
        if low.startswith(prefix):
            return label
    return host[:1].upper() + host[1:]


def device_label(remote: bool, client_ip: str | None) -> str:
    """The sender's device: a tailnet address when ``remote``, else this machine."""
    try:
        if remote:
            ip = (client_ip or "").split(",")[0].strip()
            return friendly(_tailnet_hosts().get(ip, "")) if ip else ""
        return friendly(socket.gethostname().split(".")[0])
    except Exception:
        return ""
