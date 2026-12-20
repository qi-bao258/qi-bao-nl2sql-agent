"""Stream an application state snapshot without copying live SQLite journals."""

import sqlite3
import sys
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path

root = Path.home() / ".shopkeeper"
with (
    tempfile.TemporaryDirectory() as tmp,
    tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as out,
):
    for name in ("master.key", "defaults.enc", "embedding.enc"):
        src = root / "models" / name
        if src.is_file():
            out.add(src, arcname="models/" + name)
    db = root / "usage.sqlite3"
    if db.exists():
        dst = Path(tmp) / db.name
        with (
            closing(sqlite3.connect(db)) as source,
            closing(sqlite3.connect(dst)) as target,
        ):
            source.backup(target)
        out.add(dst, arcname=db.name)
