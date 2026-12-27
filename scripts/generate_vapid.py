"""Print a new VAPID key pair for a private environment file."""

from base64 import urlsafe_b64encode

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def encode(data):
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate():
    private = ec.generate_private_key(ec.SECP256R1())
    return {
        "VAPID_PUBLIC_KEY": encode(
            private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        ),
        "VAPID_PRIVATE_KEY": encode(private.private_numbers().private_value.to_bytes(32, "big")),
    }


if __name__ == "__main__":
    for name, value in generate().items():
        print(f"{name}={value}")
