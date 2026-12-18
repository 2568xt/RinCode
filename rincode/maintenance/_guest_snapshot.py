"""Run only inside the Python guest, in isolated mode without site imports."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from pathlib import Path


def main() -> int:
    if os.geteuid() != 65534 or os.getegid() != 65534:
        return 2
    routes = Path("/proc/net/route").read_text().splitlines()[1:]
    if any(row.split()[1] == "00000000" for row in routes):
        return 2

    digest = hashlib.sha256()
    for name in sys.argv[1:]:
        path = Path(name)
        if any(p.is_symlink() for p in path.parents) or not stat.S_ISREG(path.lstat().st_mode):
            return 1
        with path.open("rb") as handle:
            data = handle.read(256 * 1024 + 1)
        if len(data) > 256 * 1024:
            return 1
        encoded = name.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    print(digest.hexdigest())
    return 0


if __name__ == "__main__":
    sys.exit(main())
