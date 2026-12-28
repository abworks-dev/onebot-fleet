"""Privacy regression checks for the distributable source tree and embedded Orca payload."""

import base64
import inspect
import io
import json
import re
import zipfile
from pathlib import Path

import pytest

from onebot_fleet import __version__
from onebot_fleet.private_reply import PrivateReplyCore, PrivateReplyScope

ROOT = Path(__file__).resolve().parents[1]
ORCA = ROOT / "orca_plugin_onebot_fleet"


def test_private_scope_requires_explicit_identifiers():
    with pytest.raises(TypeError):
        PrivateReplyScope()
    assert inspect.signature(PrivateReplyCore).parameters["scope"].default is inspect.Parameter.empty
    assert PrivateReplyScope("20001", "10001").allow_new_conversation is False
    for value in ("", "0", "not-an-id"):
        with pytest.raises(ValueError):
            PrivateReplyScope(value, "10001")


def test_installer_payload_matches_public_modules():
    assert json.loads((ORCA / "orca-plugin.json").read_text(encoding="utf-8"))["version"] == __version__
    payload = (ORCA / "src/payload.ts").read_text(encoding="utf-8")
    fields = {k: json.loads(v) for k, v in re.findall(r"^export const (\w+) = (.+)$", payload, re.M)}
    installer = base64.b64decode(fields["installer64"], validate=True)
    assert installer == (ROOT / "tools/orca_installer/provision.py").read_bytes().replace(b"\r\n", b"\n")
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(fields["runtime64"], validate=True))) as archive:
        files = archive.namelist()
        assert len(files) == len(set(files))
        assert "runtime/watch.py" in files
        assert "src/onebot_fleet/private_reply.py" not in files
        for name in files:
            assert ".." not in Path(name).parts
            assert name == "LICENSE" or name.startswith(("runtime/", "src/"))
            source = (ORCA if name.startswith("runtime/") else ROOT) / name
            data = archive.read(name)
            assert data == source.read_bytes().replace(b"\r\n", b"\n")
            assert not re.search(rb"""['"]\d{7,12}['"]""", data)
            assert not re.search(rb"(?i)[a-z]:[\\/](?:users|workspace|services)[\\/]", data)


def test_example_variables_have_no_values():
    for file in (ROOT / "examples").glob("*env.example"):
        for line in file.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                assert re.fullmatch(r"[A-Z][A-Z0-9_]*=", line.strip()), file.name


def test_platform_examples_differ_only_in_paths():
    folder = ROOT / "examples"
    for default in folder.glob("*.json"):
        windows = default.read_text(encoding="utf-8")
        posix = (folder / "posix" / default.name).read_text(encoding="utf-8")
        expected = windows.replace("C:/replace-", "/replace-")
        expected = expected.replace("local-orca/orca.exe", "local-orca/orca-ide")
        assert json.loads(posix) == json.loads(expected)
