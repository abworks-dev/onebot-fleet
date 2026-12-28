"""Runs under verified, private Windows embedded Python. Arguments and stdout never carry an account."""

import hashlib
import json
import shutil
import stat
import sys
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


def unpack(archive, destination, limit):
    seen = set()
    with ZipFile(archive) as package:
        if len(package.infolist()) > 35000:
            raise ValueError("entries")
        for item in package.infolist():
            raw = item.filename.replace("\\", "/")
            parts = PurePosixPath(raw).parts
            if (
                not parts
                or ".." in parts
                or ":" in raw
                or raw.startswith("/")
                or stat.S_ISLNK(item.external_attr >> 16)
                or item.flag_bits & 1
                or any(p.endswith((" ", ".")) or Path(p).is_reserved() for p in parts)
            ):
                raise ValueError("archive path")
            if item.is_dir():
                continue
            key = "/".join(parts).casefold()
            limit -= item.file_size
            if key in seen or limit < 0:
                raise ValueError("duplicate or oversized")
            seen.add(key)
            path = destination.joinpath(*parts)
            if not path.resolve().is_relative_to(destination.resolve()):
                raise ValueError("path escaped")
            path.parent.mkdir(parents=True, exist_ok=True)
            with package.open(item) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)


def payload(root, options):
    unpack(root / "runtime.zip", root, 8 * 1024**2)
    site = root / "python/Lib/site-packages"
    for row in options["wheels"]:
        path = Path(options["cache"]) / row["file"]
        if hashlib.file_digest(path.open("rb"), "sha256").hexdigest() != row["sha256"]:
            raise ValueError("wheel")
        unpack(path, site, 32 * 1024**2)
    pth = root / "python/python312._pth"
    pth.write_text("python312.zip\n.\nLib/site-packages\n", encoding="ascii")


def napcat(root, options):
    path = Path(options["archive"])
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != options["sha256"]:
            raise ValueError("napcat")
    unpack(path, root / "napcat", 1024**3)
    matches = [
        p.parent
        for p in (root / "napcat").rglob("index.js")
        if all(
            (p.parent / f).is_file()
            for f in ("node.exe", "wrapper.node", "napcat/napcat.mjs", "package.json")
        )
    ]
    if len(matches) != 1:
        raise ValueError("structure")
    return matches[0].relative_to(root).as_posix()


def check(root):
    sys.path.insert(0, str(root / "src"))
    sys.path.insert(0, str(root / "runtime"))
    import aiohttp

    assert Path(aiohttp.__file__).resolve().is_relative_to(root.resolve())
    assert (root / "runtime/local-bind.cjs").is_file()
    return True


def main():
    root = Path(__file__).resolve().parent
    options = json.loads(sys.stdin.buffer.read())
    op = options["op"]
    if op == "payload":
        payload(root, options)
    elif op == "napcat":
        return napcat(root, options)
    elif op == "check":
        return check(root)
    else:
        raise ValueError("unknown")
    return True


if __name__ == "__main__":
    try:
        print(json.dumps(dict(ok=True, result=main())))
    except Exception as exc:
        print(json.dumps(dict(ok=False, reason=type(exc).__name__)))
        sys.exit(1)
