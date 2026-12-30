"""Small file helpers shared by the pipelines and the web services."""
from __future__ import annotations

import os
import time
from pathlib import Path


def replace_file(tmp: Path, target: Path, *, attempts: int = 8) -> None:
    """Atomically move ``tmp`` over ``target``.

    On Windows the move is refused while anyone (a progress poll, an antivirus scan)
    has the target open, so wait briefly and retry there: at most about 0.5 s in all.
    """
    for left in range(attempts - 1, -1, -1):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if os.name != "nt" or not left:
                raise
            time.sleep(0.07)
