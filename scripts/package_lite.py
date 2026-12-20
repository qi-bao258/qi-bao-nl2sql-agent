"""Build a small, allow-listed deploy bundle from source and the compiled frontend."""

import hashlib
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = """.dockerignore .env.lite.example Dockerfile LICENSE README.md uv.lock pyproject.toml main.py
docker/docker-compose.lite.yaml docker/docker-compose.lite.tls.yaml docker/lite-roles.sh
docker/caddy/Litefile docker/mysql/dw.sql docker/mysql/meta.sql docker/mysql/ops.sql
scripts/lite.sh docs/deployment-lite.md docs/workspace-guide.md frontend/dist/index.html""".split()


def package():
    paths = [ROOT / file for file in FILES]
    for directory, pattern in [
        ("app", "*.py"),
        ("conf", "*.yaml"),
        ("conf", "*.jsonl"),
        ("prompts", "*.prompt"),
        ("frontend/dist/assets", "*.js"),
        ("frontend/dist/assets", "*.css"),
    ]:
        paths.extend(sorted((ROOT / directory).rglob(pattern)))
    html = (ROOT / "frontend/dist/index.html").read_text(encoding="utf8")
    assert any(p.suffix == ".js" and p.name in html for p in paths)
    out = ROOT / "release"
    out.mkdir(exist_ok=True)
    bundle = out / "shopkeeper-lite.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        for p in paths:
            if (
                not p.is_file()
                or p.is_symlink()
                or not p.resolve().is_relative_to(ROOT)
            ):
                raise ValueError(p)
            tf.add(
                p,
                arcname="shopkeeper-lite/" + p.relative_to(ROOT).as_posix(),
                recursive=False,
            )
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    bundle.with_suffix(".gz.sha256").write_text(
        digest + "  " + bundle.name + "\n", encoding="ascii", newline="\n"
    )
    print(bundle, len(paths), "files", bundle.stat().st_size, "bytes")


if __name__ == "__main__":
    package()
