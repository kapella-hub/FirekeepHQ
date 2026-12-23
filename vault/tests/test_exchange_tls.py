"""The exchange over a real encrypted connection: who it sends the key to, and who it does not.

Everything else about the exchange is tested against a recorded service. These run the actual
transport, because "the key only goes to the named website" rests on the certificate check, and the
address dialled is an IP, which is exactly where such a check is easily lost.
"""
import asyncio
import datetime
import ssl

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import vault.exchange as exchange
from vault.tests.test_exchange import VALUE, World, refused

pytestmark = pytest.mark.asyncio


def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def _certificate(subject, issuer, issuer_key, names=()):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (x509.CertificateBuilder().subject_name(_name(subject)).issuer_name(_name(issuer))
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1))
               .add_extension(x509.BasicConstraints(ca=not names, path_length=None), critical=True))
    if names:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False)
    return builder.sign(issuer_key or key, hashes.SHA256()), key


class Website:
    """An HTTPS server on this machine holding a certificate for `names`."""

    def __init__(self, tmp_path, ca, ca_key, names):
        certificate, key = _certificate("site", "test ca", ca_key, names)
        pem = tmp_path / f"{names[0]}.pem"
        pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption())
                        + certificate.public_bytes(serialization.Encoding.PEM))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(pem)
        self.got = []

    async def _serve(self, reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        self.got.append(head)
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nDate: today\r\nServer: site\r\n\r\n")
        for part in (b"you sent ", VALUE.encode()[:7], VALUE.encode()[7:], b" ok"):
            writer.write(b"%x\r\n%s\r\n" % (len(part), part))
            await writer.drain()
            await asyncio.sleep(0.01)
        writer.write(b"0\r\n\r\n")
        await writer.drain()
        writer.close()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0, ssl=self.context)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self.server.close()


@pytest.fixture
def ca(tmp_path, monkeypatch):
    certificate, key = _certificate("test ca", "test ca", None)
    path = tmp_path / "ca.pem"
    path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    real = exchange._trusted.__wrapped__

    def trusted():
        context = real()  # the product's own settings, plus our test authority
        context.load_verify_locations(path)
        return context
    monkeypatch.setattr(exchange, "_trusted", trusted)
    return certificate, key


async def _call(monkeypatch, port):
    w = World(monkeypatch, real=True)
    w.addresses = (["127.0.0.1"], "")
    s = await w.secret(hosts=[f"api.example.com:{port}"])
    return w, await w.call(s, path=f"/out/api.example.com:{port}/v1/x?y=1")


async def test_the_named_website_gets_the_key_and_its_echo_is_hidden(ca, tmp_path, monkeypatch):
    async with Website(tmp_path, *ca, ["api.example.com"]) as site:
        _, r = await _call(monkeypatch, site.port)
        assert r.status_code == 200 and r.text == "you sent [hidden by Firekeep] ok"
        [head] = site.got
        assert head.startswith(b"GET /v1/x?y=1 HTTP/1.1\r\n") and f"Bearer {VALUE}".encode() in head
        assert f"Host: api.example.com:{site.port}".encode() in head and b"nxs_device" not in head
        assert "server" not in r.headers and "date" not in r.headers


async def test_a_website_with_someone_elses_certificate_gets_nothing(ca, tmp_path, monkeypatch):
    async with Website(tmp_path, *ca, ["other.example.com"]) as site:
        w, r = await _call(monkeypatch, site.port)
        assert refused(r, "bad_certificate") and site.got == []
        assert [a["reason"] for a in w.alerts] == ["bad_certificate"]


async def test_a_certificate_nobody_vouches_for_gets_nothing(tmp_path, monkeypatch):
    certificate, key = _certificate("test ca", "test ca", None)
    async with Website(tmp_path, certificate, key, ["api.example.com"]) as site:
        _, r = await _call(monkeypatch, site.port)
        assert refused(r, "bad_certificate") and site.got == []


async def test_public_websites_are_trusted_whatever_this_machine_has():
    assert len(exchange._trusted().get_ca_certs()) > 50
