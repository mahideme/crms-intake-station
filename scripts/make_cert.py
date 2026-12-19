"""Make the TLS certificate the API uses on the office network (audit T1-9, SEC-04).

  python scripts\\make_cert.py HOSTPC 192.168.1.20

writes certs\\crms.crt and certs\\crms.key (valid 5 years) for the names and IP
addresses given; use the host PC's name and fixed IP. Copy only crms.crt (never
the key) to each desktop PC and set CRMS_API_CA to its path there, with
CRMS_API_URL=https://HOSTPC:8000. run_api.cmd refuses to listen on the network
without these files.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def make_cert(names: list[str], out_dir: Path, days: int = 5 * 365) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    alt: list[x509.GeneralName] = []
    for n in names:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            alt.append(x509.DNSName(n))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    crt, pem = out_dir / "crms.crt", out_dir / "crms.key"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return crt, pem


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("names", nargs="+", help="host PC name(s) and IP address(es) the desktops will use")
    p.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "certs"))
    args = p.parse_args(argv)
    crt, key = make_cert(args.names, Path(args.out))
    print(f"wrote {crt} and {key}. Keep the .key file on this PC only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
