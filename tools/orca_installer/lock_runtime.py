"""Extract the pinned x64 wheels already reviewed in this project's uv.lock."""

import json
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NAMES = set(
    "aiohappyeyeballs aiohttp aiosignal attrs frozenlist idna multidict propcache typing-extensions yarl".split()
)


def wheels():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    result = []
    for package in lock["package"]:
        name = package["name"]
        if name not in NAMES:
            continue
        choices = [
            w
            for w in package["wheels"]
            if w["url"].endswith(("cp312-cp312-win_amd64.whl", "py3-none-any.whl"))
        ]
        wheel = min(choices, key=lambda w: "win_amd64" not in w["url"])
        if not wheel["url"].startswith("https://files.pythonhosted.org/packages/"):
            raise ValueError(name)
        result.append(
            dict(
                file=wheel["url"].rsplit("/", 1)[1],
                url=wheel["url"],
                size=wheel["size"],
                sha256=wheel["hash"].removeprefix("sha256:"),
            )
        )
    if len(result) != len(NAMES):
        raise ValueError("dependency lock incomplete")
    return result


if __name__ == "__main__":
    print(json.dumps(wheels()))
