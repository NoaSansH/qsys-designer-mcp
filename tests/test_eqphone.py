"""The phone page's server: token, state, measuring through the callbacks, errors shown on the phone."""
import json
import os
import ssl
import urllib.error
import urllib.request

import pytest

from qsys_mcp import eqphone


def _server(tls=False, tmp=None):
    calls = []
    cb = {"state": lambda: {"zone": "Salle", "done": []},
          "play": lambda pos: calls.append(("play", pos)) or 27.0,
          "upload": lambda pos, path: (calls.append(("upload", pos, open(path, "rb").read())), {"kept": True})[1],
          "fit": lambda: (_ for _ in ()).throw(ValueError("1 position(s) measured")),
          "apply": lambda: {"component": "EQ"}, "revert": lambda: {}}
    return eqphone.PhoneServer(cb, port=0, ip="127.0.0.1", tls=tls, folder=tmp), calls


def _req(url, data=None, ctx=None):
    r = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(r, context=ctx, timeout=5) as f:
            return f.status, f.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_page_needs_the_token_and_drives_the_callbacks():
    srv, calls = _server()
    try:
        base = f"http://127.0.0.1:{srv.port}"
        assert _req(base + "/state")[0] == 403
        code, body = _req(srv.url)
        assert code == 200 and b"Mesurer" in body and srv.token.encode() in body
        assert json.loads(_req(f"{base}/play?pos=P1&k={srv.token}", b"")[1]) == {"seconds": 27.0}
        assert json.loads(_req(f"{base}/upload?pos=P1&k={srv.token}", b"RIFFxxxx")[1]) == {"kept": True}
        assert calls == [("play", "P1"), ("upload", "P1", b"RIFFxxxx")]
        code, body = _req(f"{base}/fit?k={srv.token}", b"")
        assert code == 500 and "1 position" in json.loads(body)["error"]          # shown on the phone
    finally:
        srv.stop()


def test_https_with_its_own_certificate(tmp_path):
    pytest.importorskip("cryptography")
    srv, _ = _server(tls=True, tmp=str(tmp_path))
    try:
        assert srv.url.startswith("https://127.0.0.1:")
        ctx = ssl.create_default_context(cafile=str(tmp_path / "phone-cert.pem"))
        assert _req(srv.url, ctx=ctx)[0] == 200                                  # valid for this address
    finally:
        srv.stop()


def test_qr_page():
    pytest.importorskip("segno")
    page = eqphone.qr_page("https://172.20.10.2:8443/?k=abc", "Salle <A>", ["https://10.0.0.5:8443/?k=abc"])
    assert "<svg" in page and "Salle &lt;A&gt;" in page and "10.0.0.5" in page


def test_a_client_that_never_finishes_the_handshake_does_not_block_others(tmp_path):
    pytest.importorskip("cryptography")
    import socket
    srv, _ = _server(tls=True, tmp=str(tmp_path))
    try:
        stuck = socket.create_connection(("127.0.0.1", srv.port))           # connects, sends nothing
        ctx = ssl.create_default_context(cafile=str(tmp_path / "phone-cert.pem"))
        assert _req(srv.url, ctx=ctx)[0] == 200
        stuck.close()
    finally:
        srv.stop()


def test_certificate_follows_apple_rules_and_is_kept(tmp_path):
    pytest.importorskip("cryptography")
    from cryptography import x509
    crt, key = eqphone.certificate(str(tmp_path), ["192.168.1.5"])
    c = x509.load_pem_x509_certificate(open(crt, "rb").read())
    assert (c.not_valid_after_utc - c.not_valid_before_utc).days <= 398
    assert not c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert x509.oid.ExtendedKeyUsageOID.SERVER_AUTH in c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert eqphone.certificate(str(tmp_path), ["192.168.1.5"]) and open(crt, "rb").read() == c.public_bytes(
        __import__("cryptography.hazmat.primitives.serialization", fromlist=["x"]).Encoding.PEM)   # same one kept
    key_before = open(key, "rb").read()
    eqphone.certificate(str(tmp_path), ["172.20.10.2"])                     # new address: new cert, same key
    assert open(key, "rb").read() == key_before and open(crt, "rb").read() != c.public_bytes(
        __import__("cryptography.hazmat.primitives.serialization", fromlist=["x"]).Encoding.PEM)


def test_a_busy_port_moves_to_the_next_one():
    a, _ = _server()
    try:
        b = eqphone.PhoneServer(a.cb, port=a.port, ip="127.0.0.1", tls=False)
        try:
            assert b.port != a.port
        finally:
            b.stop()
    finally:
        a.stop()


def test_stops_by_itself_when_nobody_uses_it():
    import time
    srv = eqphone.PhoneServer({"state": lambda: {}}, port=0, ip="127.0.0.1", tls=False, idle_s=0)
    srv._watch_every = 0.05
    srv.last -= 1
    srv._watch_once()
    assert srv._stopping.is_set()
    srv.stop()                                                              # twice is fine
