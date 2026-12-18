"""Web Push encryption (RFC 8291 / RFC 8188) and VAPID (RFC 8292).

The encryption test reproduces RFC 8291 section 5's worked example byte for
byte from its fixed keys, salt and plaintext.  Those values are the RFC's
published example, not credentials of anything.  The VAPID tests verify the
token's signature with the public key the server hands to browsers and check
its claims.
"""

import base64
import json
import os
import stat
import struct

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from web import push


def _d(s: str) -> bytes:
    s = s.replace(" ", "")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# RFC 8291, section 5 and appendix A (the published example).
RFC = {
    "plaintext": b"When I grow up, I want to be a watermelon",
    "auth": "BTBZMqHH6r4Tts7J_aSIgg",
    "ua_private": "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94",
    "ua_public": ("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcx"
                  "aOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
    "as_private": "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw",
    "as_public": ("BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIg"
                  "Dll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"),
    "salt": "DGv6ra1nlYgDCS1FRnbzlw",
    "body": ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
             "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
             "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"),
}


def _priv(b64: str):
    return ec.derive_private_key(int.from_bytes(_d(b64), "big"), ec.SECP256R1())


def test_reproduces_the_rfc_8291_worked_example():
    sender = _priv(RFC["as_private"])
    assert push._public_point(sender) == _d(RFC["as_public"])
    body = push.encrypt(RFC["plaintext"], _d(RFC["ua_public"]), _d(RFC["auth"]),
                        salt=_d(RFC["salt"]), sender_key=sender)
    assert body == _d(RFC["body"])


def _decrypt(body: bytes, ua_private, auth: bytes) -> bytes:
    """The receiving side of RFC 8291 / RFC 8188, written from the RFC."""
    salt, rs, idlen = body[:16], struct.unpack("!I", body[16:20])[0], body[20]
    as_public = body[21:21 + idlen]
    ua_public = push._public_point(ua_private)
    shared = ua_private.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    cek, nonce = push.content_keys(shared, auth, ua_public, as_public, salt)
    assert rs == 4096
    padded = AESGCM(cek).decrypt(nonce, body[21 + idlen:], None)
    text = padded.rstrip(b"\x00")
    assert text[-1:] == b"\x02"     # the delimiter of the last record
    return text[:-1]


def test_a_fresh_message_decrypts_on_the_device_and_differs_each_time():
    device = ec.generate_private_key(ec.SECP256R1())
    secret = os.urandom(16)
    msg = json.dumps({"title": "Release notes", "body": "Pick one"}).encode()
    a = push.encrypt(msg, push._public_point(device), secret)
    b = push.encrypt(msg, push._public_point(device), secret)
    assert a != b                   # new salt and sender key every message
    assert _decrypt(a, device, secret) == msg
    assert _decrypt(b, device, secret) == msg
    # The RFC's own body decrypts with the receiver's key too.
    assert _decrypt(_d(RFC["body"]), _priv(RFC["ua_private"]), _d(RFC["auth"])) == RFC["plaintext"]


def test_encrypt_refuses_bad_inputs():
    device = push._public_point(ec.generate_private_key(ec.SECP256R1()))
    with pytest.raises(ValueError):
        push.encrypt(b"x" * (push.MAX_PLAINTEXT + 1), device, os.urandom(16))
    with pytest.raises(ValueError):
        push.encrypt(b"x", device, os.urandom(15))
    with pytest.raises(ValueError):
        push.encrypt(b"x", device[:64], os.urandom(16))


# ---------------------------------------------------------------- VAPID

@pytest.fixture
def keyfile(tmp_path, monkeypatch):
    path = tmp_path / "data" / "push_vapid.json"
    monkeypatch.setattr(push, "VAPID_PATH", path)
    monkeypatch.setattr(push, "_vapid", {"path": None, "mtime": None, "signer": None, "public": ""})
    monkeypatch.setattr(push, "_config", lambda: {})
    return path


def _verify(token: str, public_b64: str) -> dict:
    head, claims, sig = token.split(".")
    raw = _d(sig)
    assert len(raw) == 64
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _d(public_b64))
    pub.verify(der, (head + "." + claims).encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(_d(head)) == {"typ": "JWT", "alg": "ES256"}
    return json.loads(_d(claims))


def test_vapid_token_is_signed_by_the_published_key_with_valid_claims(keyfile):
    pub = push.public_key_b64url()
    assert len(_d(pub)) == 65 and _d(pub)[0] == 4
    now = 1_900_000_000
    endpoint = "https://fcm.googleapis.com/fcm/send/abc123"
    header = push.vapid_authorization(endpoint, now=now)
    assert header.startswith("vapid t=") and header.endswith(", k=" + pub)
    token = header[len("vapid t="):header.index(", k=")]
    claims = _verify(token, pub)
    assert claims["aud"] == "https://fcm.googleapis.com"
    assert now < claims["exp"] <= now + 24 * 3600
    assert claims["sub"].startswith(("https://", "mailto:"))
    # A token changed after signing does not verify.
    head, _body, sig = token.split(".")
    forged = (head + "." + push._b64u(json.dumps({**claims, "aud": "https://example.org"}).encode())
              + "." + sig)
    with pytest.raises(InvalidSignature):
        _verify(forged, pub)


def test_contact_comes_from_the_preference_when_usable(keyfile, monkeypatch):
    monkeypatch.setattr(push, "_config", lambda: {"push_contact": "mailto:ops@example.com"})
    assert push.contact() == "mailto:ops@example.com"
    for bad in ("ops@example.com", "http://example.com", "mailto:nobody", "https://a b.com", 7):
        monkeypatch.setattr(push, "_config", lambda bad=bad: {"push_contact": bad})
        assert push.contact() == push.DEFAULT_CONTACT


def test_key_file_is_private_reused_and_replaced_when_unreadable(keyfile, caplog):
    first = push.public_key_b64url()
    assert keyfile.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(keyfile.stat().st_mode) == 0o600
    assert push.public_key_b64url() == first
    # A new process (empty cache) reads the same pair back.
    push._vapid.update(signer=None, mtime=None)
    assert push.public_key_b64url() == first
    private = json.loads(keyfile.read_text())["private"]
    assert private not in caplog.text
    keyfile.write_text("{not json")
    push._vapid.update(signer=None, mtime=None)
    second = push.public_key_b64url()
    assert second != first and json.loads(keyfile.read_text())["public"] == second
    assert private not in caplog.text
