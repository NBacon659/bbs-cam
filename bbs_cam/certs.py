"""TLS certificate for the LAN.

iOS Safari only exposes the camera (getUserMedia) on a secure origin, so the
page must be served over HTTPS. We mint two certificates:

* a throwaway CA, whose private key is used once and never written to disk
* a server ("leaf") certificate for the PC's LAN IP, signed by that CA

The CA certificate is what the phone can optionally install and trust. Because
its key no longer exists, nothing on this PC can be used to forge certificates
for other sites. The only key on disk belongs to the leaf, which is not a CA
and is only valid for this PC's address. Both are regenerated automatically
when the IP changes.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import json
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

# iOS rejects TLS server certs valid for more than 825 days; stay well under.
VALID_DAYS = 365
# Bump when the certificate layout changes so old files are regenerated.
FORMAT = 2


def _name(common_name: str) -> x509.Name:
    return x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "BaconBitsStudio"),
    ])


def ensure_cert(cert_dir: Path, ip: str) -> tuple[Path, Path, Path]:
    """Return (server chain, server key, CA certificate) paths, creating them if needed."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_path = cert_dir / "bbs-cam.crt"
    key_path = cert_dir / "bbs-cam.key"
    ca_path = cert_dir / "bbs-cam-ca.crt"
    meta_path = cert_dir / "meta.json"

    if all(p.exists() for p in (cert_path, key_path, ca_path, meta_path)):
        try:
            meta = json.loads(meta_path.read_text())
            expires = dt.datetime.fromisoformat(meta["expires"])
            fresh = expires - dt.datetime.now(dt.timezone.utc) > dt.timedelta(days=7)
            if meta.get("format") == FORMAT and meta.get("ip") == ip and fresh:
                return cert_path, key_path, ca_path
        except (ValueError, KeyError, TypeError):
            pass  # corrupt meta -> regenerate

    now = dt.datetime.now(dt.timezone.utc)
    not_before = now - dt.timedelta(minutes=5)
    expires = now + dt.timedelta(days=VALID_DAYS)
    address = ipaddress.ip_address(ip)

    # --- throwaway CA: this key only ever lives in memory -----------------
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = _name(f"BBS-Cam local CA ({ip})")
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(expires)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, key_cert_sign=True, crl_sign=False,
                content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    # --- server certificate: not a CA, only valid for this PC -------------
    key = ec.generate_private_key(ec.SECP256R1())
    san = x509.SubjectAlternativeName([
        x509.IPAddress(address),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.DNSName("localhost"),
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(f"BBS-Cam {ip}"))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(expires)
        .add_extension(san, critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=False, crl_sign=False,
                content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    del ca_key  # never persisted: nothing can sign with this CA again

    pem = serialization.Encoding.PEM
    key_path.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    # The server presents leaf + CA so a phone that trusts the CA can build the chain.
    cert_path.write_bytes(cert.public_bytes(pem) + ca_cert.public_bytes(pem))
    ca_path.write_bytes(ca_cert.public_bytes(pem))
    meta_path.write_text(json.dumps({"format": FORMAT, "ip": ip, "expires": expires.isoformat()}))
    return cert_path, key_path, ca_path
