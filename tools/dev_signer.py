"""Create short-lived local C2PA test credentials outside the repository.

Run python tools/dev_signer.py ../signer from the project root. Keep the
directory private and delete it after testing. Only the leaf signing key is
saved. The root and issuing CA keys exist solely in this process.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ObjectIdentifier


_CLAIM_SIGNING = ObjectIdentifier('1.3.6.1.4.1.62558.2.1')
_DOCUMENT_SIGNING = ObjectIdentifier('1.3.6.1.5.5.7.3.36')
_PEM = serialization.Encoding.PEM


def _issue(role, start, expires, issuer=None, *, path_length=None):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, 'CutForge Development Only'),
        x509.NameAttribute(NameOID.COMMON_NAME, 'CutForge Test ' + role),
    ])
    authority, ca_key = (issuer[0].subject, issuer[1]) if issuer else (subject, key)
    is_ca = path_length is not None
    usage = x509.KeyUsage(digital_signature=not is_ca, content_commitment=False,
                          key_encipherment=False, data_encipherment=False,
                          key_agreement=False, key_cert_sign=is_ca, crl_sign=is_ca,
                          encipher_only=False, decipher_only=False)
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(authority)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(start).not_valid_after(expires)
            .add_extension(x509.BasicConstraints(ca=is_ca, path_length=path_length), critical=True)
            .add_extension(usage, critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                           critical=False))
    if not is_ca:
        cert = cert.add_extension(x509.ExtendedKeyUsage([_CLAIM_SIGNING, _DOCUMENT_SIGNING]),
                                  critical=False)
    return cert.sign(ca_key, hashes.SHA256()), key


def create(directory):
    directory = Path(directory).resolve()
    if directory.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError('Choose a new private directory outside the CutForge repository')
    now = datetime.now(timezone.utc).replace(microsecond=0)
    valid = (now - timedelta(minutes=5), now + timedelta(days=30))
    root = _issue('Root CA', *valid, path_length=1)
    issuer = _issue('Issuing CA', *valid, root, path_length=0)
    leaf, key = _issue('C2PA Signer', *valid, issuer)
    directory.mkdir(mode=0o700, exist_ok=False)
    # Keep the trust anchor separate from the COSE certificate chain.
    (directory / 'ca.pem').write_bytes(root[0].public_bytes(_PEM))
    (directory / 'chain.pem').write_bytes(leaf.public_bytes(_PEM) + issuer[0].public_bytes(_PEM))
    fd = os.open(directory / 'key.pem', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(key.private_bytes(_PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return dict(purpose='DEVELOPMENT ONLY', algorithm='ES256',
                certificate_sha256=leaf.fingerprint(hashes.SHA256()).hex(),
                ca_sha256=root[0].fingerprint(hashes.SHA256()).hex(),
                expires_utc=valid[1].isoformat())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='New private directory for the local test identity')
    args = parser.parse_args()
    try:
        print(json.dumps(create(args.directory), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
