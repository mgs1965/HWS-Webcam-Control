#!/usr/bin/env python3
"""HWS production recovery execution authorisation."""

import os
import stat
from pathlib import Path

AUTHORISATION = Path(
    "/etc/weathercam/recovery-authorisation.conf"
)


def check_authorisation(path=AUTHORISATION):
    """Fail closed unless production execution is authorised."""

    path = Path(path)

    info = path.lstat()

    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("Authorisation must be a regular file")

    if info.st_uid != 0 or info.st_gid != 0:
        raise RuntimeError("Authorisation ownership invalid")

    if stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("Authorisation permissions invalid")

    content = path.read_text().strip()

    if content != "HWS_PRODUCTION_RECOVERY_ENABLED=1":
        raise RuntimeError("Production recovery not authorised")

    return True


def main():
    try:
        check_authorisation()
    except (OSError, RuntimeError) as exc:
        print("PRODUCTION RECOVERY: DISABLED")
        print("Reason:", exc)
        return 1

    print("PRODUCTION RECOVERY: AUTHORISED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
