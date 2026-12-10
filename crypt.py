"""Encrypt / decrypt private files (your wallet view and trade history) so they can sit on the public state branch.

  python crypt.py enc me.json my_seen.json   -> writes me.json.enc, my_seen.json.enc and deletes the plain files
  python crypt.py dec me.json my_seen.json   -> reads the .enc files and writes the plain files

The key comes from the ME_KEY environment variable (GitHub secret) or me_key.txt on the laptop. Never commit it.
"""
import os, sys

from cryptography.fernet import Fernet, InvalidToken

HERE = os.path.dirname(os.path.abspath(__file__))


def key():
    k = os.environ.get("ME_KEY")
    if not k:
        try:
            with open(os.path.join(HERE, "me_key.txt"), encoding="utf-8") as f:
                k = f.read().strip()
        except OSError:
            return None
    return Fernet(k.encode())


def enc(name):
    path = os.path.join(HERE, name)
    if os.path.exists(path):
        with open(path, "rb") as f:
            data = key().encrypt(f.read())
        with open(path + ".enc", "wb") as f:
            f.write(data)
        os.remove(path)


def dec(name):
    path = os.path.join(HERE, name)
    if not os.path.exists(path + ".enc") or key() is None:
        return False
    try:
        with open(path + ".enc", "rb") as f:
            data = key().decrypt(f.read())
    except InvalidToken:
        print(f"{name}: wrong key, cannot decrypt")
        return False
    with open(path, "wb") as f:
        f.write(data)
    return True


if __name__ == "__main__":
    fn = {"enc": enc, "dec": dec}[sys.argv[1]]
    for n in sys.argv[2:]:
        fn(n)
