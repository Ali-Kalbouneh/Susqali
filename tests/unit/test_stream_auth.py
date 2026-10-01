from base64 import b64decode

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

from susqali.adapters.kalshi.auth import KalshiAuthenticationError, KalshiCredentials


def pem(key: rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey | ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


@pytest.mark.parametrize("rsa_key", [True, False])
def test_handshake_signature_uses_exact_documented_message_and_algorithm(rsa_key: bool) -> None:
    key = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if rsa_key
        else ed25519.Ed25519PrivateKey.generate()
    )
    creds = KalshiCredentials.from_pem("synthetic-key-id", pem(key))
    headers = creds.websocket_headers(1234)
    assert headers["KALSHI-ACCESS-TIMESTAMP"] == "1234"
    assert headers["KALSHI-ACCESS-KEY"] == "synthetic-key-id"
    signature = b64decode(headers["KALSHI-ACCESS-SIGNATURE"])
    if isinstance(key, rsa.RSAPrivateKey):
        key.public_key().verify(
            signature,
            b"1234GET/trade-api/ws/v2",
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            hashes.SHA256(),
        )
    else:
        key.public_key().verify(signature, b"1234GET/trade-api/ws/v2")
    assert "synthetic-key-id" not in repr(creds)
    assert pem(key) not in repr(creds)


@pytest.mark.parametrize("value", [-1, True, 253402300800000])
def test_signing_rejects_invalid_timestamp(value: int) -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    with pytest.raises(KalshiAuthenticationError):
        KalshiCredentials.from_pem("synthetic", pem(key)).websocket_headers(value)


def test_invalid_pem_and_unsupported_key_fail_redacted() -> None:
    for value in ("private-test-input", "x" * 65537, pem(ec.generate_private_key(ec.SECP256R1()))):
        with pytest.raises(KalshiAuthenticationError, match="invalid_kalshi_credentials"):
            KalshiCredentials.from_pem("synthetic", value)
