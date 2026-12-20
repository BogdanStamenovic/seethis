import base64
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives import serialization as s
for name in ("A", "S"):
    k = X25519PrivateKey.generate()
    priv = k.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())
    pub = k.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
    print(f"PRIV_{name}={base64.b64encode(priv).decode()}")
    print(f"PUB_{name}={base64.b64encode(pub).decode()}")
