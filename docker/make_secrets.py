"""Make the three secrets docker-compose.app.yml mounts, once: the gateway's ticket key and the two MCP tokens.

    python docker/make_secrets.py                  # state/secrets/ (gitignored)
    python docker/make_secrets.py --dir other/dir  # elsewhere (then A2A_SECRETS=other/dir for docker compose)

    gateway_key      signs the tickets (the service) and checks them (the gateway)
    gateway_token    lets a caller talk to the gateway container at all
    evidence_token   lets a caller talk to the evidence container

A file that already exists is kept, never overwritten: a new key would make every ticket in flight invalid.
To change them, stop the containers, delete the folder, run this again and start them. If the containers
were started before the secrets existed, Docker left an empty folder in each file's place: those are
replaced. Standard library only.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

NAMES = ("gateway_key", "gateway_token", "evidence_token")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dir", type=Path, default=Path(__file__).resolve().parent.parent / "state" / "secrets")
    args = p.parse_args()
    folder: Path = args.dir
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)  # on Linux: only this user can list or open it (Windows ignores the mode)
    for name in NAMES:
        path = folder / name
        if path.is_dir():
            if any(path.iterdir()):
                print(f"error {path} is a folder with files in it: move it away and run this again", file=sys.stderr)
                return 1
            path.rmdir()  # the empty folder Docker mounts when a secret file is missing
            print("(an empty folder Docker made was in the way: replaced with the file)")
        elif path.exists():
            print(f"kept  {path}")
            continue
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)  # the containers' user must read the file
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(secrets.token_urlsafe(48) + "\n")
        print(f"made  {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
