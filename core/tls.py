"""Obsługa TLS 1.3 (HTTPS), lokalnych certyfikatów samopodpisanych offline oraz klucza sesji."""

from __future__ import annotations

import datetime
import ipaddress
import logging
import os
import secrets
import shutil
import socket
import ssl
import subprocess
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_PLACEHOLDER_SECRET = "tdc-local-secret-change-me"


def resolve_secret_key(configured_key: Optional[str], key_file: str = ".secret_key") -> str:
    """
    Zwraca bezpieczny klucz podpisywania sesji Flask.
    Jeśli w config.json nadal jest domyślny placeholder z repozytorium, generuje
    lokalny losowy klucz 256-bitowy w pliku `.secret_key` (ignorowanym przez git).
    """
    if configured_key and configured_key.strip() and configured_key.strip() != DEFAULT_PLACEHOLDER_SECRET:
        return configured_key.strip()

    if key_file and os.path.isfile(key_file):
        try:
            with open(key_file, "r", encoding="utf-8") as f:
                existing = f.read().strip()
            if len(existing) >= 32:
                return existing
        except OSError as exc:
            logger.warning("[Security] Nie udało się odczytać %s: %s", key_file, exc)

    generated = secrets.token_hex(32)
    if key_file:
        try:
            parent = os.path.dirname(os.path.abspath(key_file))
            if parent and not os.path.exists(parent):
                os.makedirs(parent, exist_ok=True)
            with open(key_file, "w", encoding="utf-8") as f:
                f.write(generated + "\n")
            if os.name == "posix":
                os.chmod(key_file, 0o600)
        except OSError as exc:
            logger.warning("[Security] Nie udało się zapisać lokalnego klucza %s: %s", key_file, exc)
    return generated


def _collect_local_sans() -> Tuple[List[str], List[str]]:
    """Zbiera lokalne nazwy DNS i adresy IPv4 do pola Subject Alternative Name (SAN)."""
    dns_names = {"localhost"}
    ip_addrs = {"127.0.0.1"}

    try:
        hostname = socket.gethostname()
        if hostname:
            dns_names.add(hostname)
            for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
                addr = info[4][0]
                if addr and not addr.startswith("127."):
                    ip_addrs.add(addr)
    except OSError:
        pass

    return sorted(dns_names), sorted(ip_addrs)


def _find_openssl_binary() -> Optional[str]:
    found = shutil.which("openssl")
    if found:
        return found
    for candidate in (
        "/usr/bin/openssl",
        "/usr/local/bin/openssl",
        r"C:\Program Files\Git\usr\bin\openssl.exe",
        r"C:\Program Files\OpenSSL-Win64\bin\openssl.exe",
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


def _generate_cert_with_cryptography(
    cert_path: str,
    key_path: str,
    common_name: str,
    days_valid: int,
    dns_names: List[str],
    ip_addrs: List[str],
) -> bool:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except ImportError:
        return False

    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])

    san_entries: List[x509.GeneralName] = [x509.DNSName(d) for d in dns_names]
    for ip_str in ip_addrs:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            pass

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days_valid))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )

    with open(key_path, "wb") as f:
        f.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    return True


def _generate_cert_with_openssl(
    cert_path: str,
    key_path: str,
    common_name: str,
    days_valid: int,
    dns_names: List[str],
    ip_addrs: List[str],
) -> bool:
    import tempfile

    openssl_bin = _find_openssl_binary()
    if not openssl_bin:
        return False

    san_items = [f"DNS:{d}" for d in dns_names] + [f"IP:{ip}" for ip in ip_addrs]
    san_value = ",".join(san_items)

    cnf_text = (
        "[req]\n"
        "distinguished_name = dn\n"
        "x509_extensions = v3_ext\n"
        "prompt = no\n"
        "[dn]\n"
        f"CN = {common_name}\n"
        "[v3_ext]\n"
        "basicConstraints = CA:FALSE\n"
        "keyUsage = digitalSignature, keyEncipherment\n"
        "extendedKeyUsage = serverAuth\n"
        f"subjectAltName = {san_value}\n"
    )
    env = os.environ.copy()
    env["MSYS_NO_PATHCONV"] = "1"

    tmp_cnf = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".cnf", delete=False, encoding="utf-8") as f:
            f.write(cnf_text)
            tmp_cnf = f.name

        cmd = [
            openssl_bin,
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-config",
            tmp_cnf,
            "-keyout",
            key_path,
            "-out",
            cert_path,
            "-days",
            str(days_valid),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
        if res.returncode == 0 and os.path.isfile(cert_path) and os.path.isfile(key_path):
            return True

        fallback_cmd = [
            openssl_bin,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-config",
            tmp_cnf,
            "-keyout",
            key_path,
            "-out",
            cert_path,
            "-days",
            str(days_valid),
        ]
        res2 = subprocess.run(fallback_cmd, capture_output=True, text=True, env=env, check=False)
        return res2.returncode == 0 and os.path.isfile(cert_path) and os.path.isfile(key_path)
    finally:
        if tmp_cnf and os.path.exists(tmp_cnf):
            try:
                os.remove(tmp_cnf)
            except OSError:
                pass


def ensure_tls_certificate(
    cert_path: str = "certs/server.crt",
    key_path: str = "certs/server.key",
    common_name: str = "tdc-tia-v110",
    days_valid: int = 825,
) -> Tuple[str, str]:
    """
    Zapewnia obecność lokalnego certyfikatu X.509 i klucza prywatnego (100% offline).
    Jeśli pliki już istnieją, zwraca ich ścieżki bez nadpisywania.
    """
    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        return cert_path, key_path

    for p in (cert_path, key_path):
        parent = os.path.dirname(os.path.abspath(p))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)

    dns_names, ip_addrs = _collect_local_sans()

    generated = _generate_cert_with_cryptography(
        cert_path, key_path, common_name, days_valid, dns_names, ip_addrs
    )
    if not generated:
        generated = _generate_cert_with_openssl(
            cert_path, key_path, common_name, days_valid, dns_names, ip_addrs
        )

    if not generated:
        raise RuntimeError(
            "Nie można automatycznie wygenerować certyfikatu TLS 1.3 (brak biblioteki Python "
            "'cryptography' oraz narzędzia 'openssl'). Zainstaluj 'pip install cryptography' "
            "lub pakiet systemowy 'openssl', albo dostarcz własne pliki certs/server.crt i certs/server.key."
        )

    if os.name == "posix":
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass

    logger.info(
        "[TLS] Wygenerowano lokalny certyfikat X.509 (%s) dla SAN: %s %s",
        cert_path,
        dns_names,
        ip_addrs,
    )
    return cert_path, key_path


def build_tls13_server_context(cert_path: str, key_path: str) -> ssl.SSLContext:
    """Tworzy kontekst SSLContext serwera wymuszający wyłącznie szyfrowanie TLS 1.3."""
    if not getattr(ssl, "HAS_TLSv1_3", False):
        raise RuntimeError(
            f"Ta instalacja Pythona/OpenSSL ({ssl.OPENSSL_VERSION}) nie obsługuje TLS 1.3."
        )

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
    return ctx


def build_tls13_client_context(
    cafile: Optional[str] = None,
    verify: bool = False,
) -> ssl.SSLContext:
    """
    Tworzy kontekst klienta wymuszający TLS 1.3 (używany przez cli.py).
    Dla lokalnego certyfikatu samopodpisanego można podać `cafile` lub `verify=False`.
    """
    if not getattr(ssl, "HAS_TLSv1_3", False):
        raise RuntimeError(
            f"Ta instalacja Pythona/OpenSSL ({ssl.OPENSSL_VERSION}) nie obsługuje TLS 1.3."
        )

    if verify:
        ctx = ssl.create_default_context(cafile=cafile)
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    return ctx
