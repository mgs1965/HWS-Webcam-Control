#!/usr/bin/env python3
"""Stage 8 clone-only execution authorisation."""

import argparse
import stat
from pathlib import Path
from uuid import UUID

AUTHORISATION = Path(
    "/etc/weathercam/stage8-clone-authorisation.conf"
)

EXPECTED = "HWS_STAGE8_CLONE_RECOVERY_ENABLED=1"


def parse_authorisation(content):
    """Parse clone-bound approval without granting execution permission."""
    lines = content.strip().splitlines()
    if (
        len(lines) != 3
        or lines[0] != EXPECTED
        or not lines[1].startswith("HWS_STAGE8_REHEARSAL_BASE=/")
        or not lines[2].startswith("HWS_STAGE8_AUTHORISATION_ID=")
    ):
        raise RuntimeError("Stage 8 clone recovery not authorised")
    base_text = lines[1].partition("=")[2]
    base = Path(base_text)
    authorisation_id = lines[2].partition("=")[2]
    try:
        canonical_id = str(UUID(authorisation_id))
    except ValueError as exc:
        raise RuntimeError("Stage 8 clone recovery not authorised: invalid UUID") from exc
    if canonical_id != authorisation_id:
        raise RuntimeError("Stage 8 clone recovery not authorised: noncanonical UUID")
    if (
        not base.is_absolute()
        or str(base) != base_text
        or ".." in base.parts
        or "\x00" in base_text
    ):
        raise RuntimeError("Stage 8 clone recovery not authorised: invalid directory")
    return base, authorisation_id


def check_authorisation(path=AUTHORISATION):
    path = Path(path)

    info = path.lstat()

    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("Invalid authorisation file")

    if info.st_uid != 0 or info.st_gid != 0:
        raise RuntimeError("Invalid authorisation ownership")

    if stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("Invalid authorisation permissions")

    parse_authorisation(path.read_text())

    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorisation-file", type=Path, default=AUTHORISATION)
    args = parser.parse_args(argv)
    try:
        check_authorisation(args.authorisation_file)
    except (OSError, RuntimeError):
        print("STAGE 8 CLONE RECOVERY: DISABLED")
        return 1

    print("STAGE 8 CLONE RECOVERY: AUTHORISED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
