#!/usr/bin/env python3
"""Stage 7 clone-only recovery authorisation.

Fail closed unless explicitly authorised.
Does not authorise production recovery.
"""

import stat
from pathlib import Path

AUTHORISATION = Path(
    "/etc/weathercam/stage7-clone-authorisation.conf"
)

EXPECTED = "HWS_STAGE7_CLONE_RECOVERY_ENABLED=1"


def check_authorisation(path=AUTHORISATION):
    """Require explicit root-controlled clone authorisation."""

    path = Path(path)

    info = path.lstat()

    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("Clone authorisation must be regular file")

    if info.st_uid != 0 or info.st_gid != 0:
        raise RuntimeError("Clone authorisation ownership invalid")

    if stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("Clone authorisation permissions invalid")

    if path.read_text().strip() != EXPECTED:
        raise RuntimeError("Stage 7 clone recovery not authorised")

    return True


def main():
    try:
        check_authorisation()
    except (OSError, RuntimeError):
        print("STAGE 7 CLONE RECOVERY: DISABLED")
        return 1

    print("STAGE 7 CLONE RECOVERY: AUTHORISED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
