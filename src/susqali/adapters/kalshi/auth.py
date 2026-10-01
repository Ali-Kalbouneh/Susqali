"""Memory-only Kalshi handshake signing, restricted to the market-data WS path."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass, field

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from susqali.operations.secrets import ApiCredential


class KalshiAuthenticationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class KalshiCredentials:
    key_id: ApiCredential = field(repr=False)
    private_key: rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey = field(repr=False)

    @classmethod
    def from_pem(cls, key_id: str, pem: str) -> KalshiCredentials:
        try:
            if not isinstance(pem, str) or len(pem) > 65536:
                raise ValueError
            key = serialization.load_pem_private_key(pem.encode(), password=None)
            if not isinstance(key, (rsa.RSAPrivateKey, ed25519.Ed25519PrivateKey)):
                raise ValueError
            return cls(ApiCredential(key_id), key)
        except (ValueError, TypeError):
            raise KalshiAuthenticationError("invalid_kalshi_credentials") from None

    def websocket_headers(self, timestamp_ms: int) -> dict[str, str]:
        if type(timestamp_ms) is not int or not 0 <= timestamp_ms <= 253402300799999:
            raise KalshiAuthenticationError("invalid_authentication_timestamp")
        message = f"{timestamp_ms}GET/trade-api/ws/v2".encode()
        if isinstance(self.private_key, ed25519.Ed25519PrivateKey):
            signature = self.private_key.sign(message)
        else:
            signature = self.private_key.sign(
                message,
                padding.PSS(
                    mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH
                ),
                hashes.SHA256(),
            )
        return {
            "KALSHI-ACCESS-KEY": self.key_id.value,
            "KALSHI-ACCESS-SIGNATURE": b64encode(signature).decode(),
            "KALSHI-ACCESS-TIMESTAMP": str(timestamp_ms),
        }
