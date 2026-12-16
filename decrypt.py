
import json

from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305


def main():
    print("=" * 55)
    print("             EARTHENTROPY DECRYPTOR")
    print("=" * 55)

    key_path = Path("encrypted/key.bin")
    message_path = Path("encrypted/message.json")

    if not key_path.exists() or not message_path.exists():
        print("[!] Key or encrypted message not found.")
        return

    with open(key_path, "rb") as f:
        key = f.read()

    if len(key) != 32:
        print("[!] Invalid encryption key.")
        return

    with open(message_path, "r") as f:
        data = json.load(f)

    nonce = bytes.fromhex(data["nonce"])
    ciphertext = bytes.fromhex(data["ciphertext"])

    if len(nonce) != 12:
        print("[!] Invalid nonce.")
        return

    cipher = ChaCha20Poly1305(key)

    try:
        plaintext = cipher.decrypt(
            nonce,
            ciphertext,
            None
        )

        print("\n[+] Authentication successful.")
        print("[+] Decrypted text:")
        print(plaintext.decode("utf-8"))

    except Exception:
        print("[!] Decryption failed.")
        print("[!] Wrong key or modified ciphertext.")


if __name__ == "__main__":
    main()
