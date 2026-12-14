import datetime
import ipaddress
import os
import socket

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def get_local_ips():
    """Finds all addresses this PC currently has (Wi-Fi, Tailscale, etc.)."""
    ips = {"127.0.0.1"}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    return sorted(ips)


def ensure_cert(folder):
    """Creates cert.pem + key.pem in `folder` if missing, empty or broken."""
    cert_path = os.path.join(folder, "cert.pem")
    key_path = os.path.join(folder, "key.pem")

    ok = (os.path.exists(cert_path) and os.path.getsize(cert_path) > 0
          and os.path.exists(key_path) and os.path.getsize(key_path) > 0)
    if ok:
        return True

    print("Creating HTTPS certificate automatically...")
    ips = get_local_ips()
    print("Covering addresses:", ips)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PCRemote")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PCRemote")]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ips]
                + [x509.DNSName("localhost")]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ))
    print("HTTPS certificate created:", cert_path)
    return True


if __name__ == "__main__":
    ensure_cert(os.getcwd())
    print("Done.")