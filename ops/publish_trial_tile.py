"""Publish and verify only the public trial status feed."""

import ftplib
import runpy
from pathlib import Path

NAME = 'collection-trial.json'


def main():
    dashboard = runpy.run_path('/mnt/weathercam/app/current/weathercam_dashboard/dashboard.py')
    local = Path('/mnt/weathercam/dashboard') / NAME
    expected = local.read_bytes()
    ftp = dashboard['ftp_client']()
    if ftp is None:
        raise RuntimeError('Dashboard publishing is not configured')
    with ftp:
        temporary = NAME + '.uploading'
        with local.open('rb') as handle:
            ftp.storbinary('STOR ' + temporary, handle)
        try:
            ftp.rename(temporary, NAME)
        except ftplib.error_perm:
            ftp.delete(NAME)
            ftp.rename(temporary, NAME)
        received = bytearray()
        ftp.retrbinary('RETR ' + NAME, received.extend)
        if received != expected:
            raise RuntimeError('Published trial status did not match the local feed')
    print('Trial status feed published and verified')


if __name__ == '__main__':
    main()
