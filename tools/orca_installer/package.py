"""Make a folder-installable source zip with no QQ data or third-party binaries."""

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build import PLUGIN, build  # noqa: E402 - isolated runtime path is configured above


def package(directory):
    sys.argv.append("--check")
    build()
    manifest = json.loads((PLUGIN / "orca-plugin.json").read_text(encoding="utf8"))
    files = (
        ["orca-plugin.json", "README.md", "LICENSE", "downloads.json"]
        + ["src/" + n for n in ("install.ts", "panel.ts", "panel.html", "view.ts", "worker.ts", "payload.ts")]
        + [
            "runtime/" + n
            for n in (
                "access.py",
                "accounts.py",
                "desktop.py",
                "directory.py",
                "fleet.py",
                "stability.py",
                "watch.py",
                "desktop.ps1",
                "local-bind.cjs",
                "managed_napcat.py",
                "personal.py",
                "personal_runtime.py",
            )
        ]
    )
    name = "OneBot-Fleet-Orca-v" + manifest["version"] + "-win-x64"
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / (name + ".zip")
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for item in files:
            file = PLUGIN / item
            raw = file.read_bytes()
            if file.resolve() != file or re.search(
                rb"(?i)[A-Z]:[\\/](?:Users|Workspace|Services)[\\/]|private_key", raw
            ):
                raise ValueError("Unexpected private content in " + item)
            z = zipfile.ZipInfo("onebot-fleet/" + item, date_time=(2026, 1, 1, 0, 0, 0))
            z.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(z, raw)
    with zipfile.ZipFile(output) as archive:
        assert len(archive.namelist()) == len(files) and archive.testzip() is None
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    with output.with_suffix(".sha256").open("x", encoding="ascii") as f:
        f.write(digest + "  " + output.name + "\n")
    print(output.name, len(files), output.stat().st_size, digest)


if __name__ == "__main__":
    package(Path(sys.argv[1]).resolve())
