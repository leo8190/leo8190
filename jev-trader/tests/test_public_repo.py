"""The repo is public: nothing that identifies a machine, an account or a key may be committed."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(
    r"/(?:Users|home)/[A-Za-z][\w.-]+/"  # a personal folder
    r"|sk-(?:ant-)?[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{30,}|ops_ey[\w-]{20,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b[a-z2-7]{26}\b"  # a 1Password item id
)


FAKE = re.compile(r"sk-(?:ant-)?[\w-]*(?:secret|fake|test|abc|123)[\w-]*", re.I)  # made up by the redaction tests


def committed(root: Path = ROOT) -> list[Path]:
    """Every file git has or would add, of any type. Ignored files (.env, logs) never leave the machine."""
    try:
        names = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                               capture_output=True, check=True).stdout.decode()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [root / name for name in names.split("\0") if name and (root / name).is_file()]


def leaks(root: Path = ROOT) -> list[str]:
    return [f"{p.relative_to(root)}:{n}" for p in committed(root) if p.name != Path(__file__).name
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
            if FORBIDDEN.search(FAKE.sub("", line))]


def test_no_personal_data_in_the_files():
    assert not leaks()  # the place only: printing the line would leak it into the CI log


@pytest.mark.parametrize("line", ["/Users/" + "alguien/Documents", "ghp_" + "a1" * 18, "AKIA" + "ABCD2345" * 2,
                                  "id " + "abcd2345wxyz" * 2 + "ab"])
def test_the_check_catches(line):
    assert FORBIDDEN.search(line + "/")


@pytest.mark.parametrize("name", ["com.x.plist", "run.sh", "Makefile", "notes.md"])
def test_every_kind_of_file_is_read(tmp_path, name):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / name).write_text("ok\n/Users/" + "alguien/x\n")
    (tmp_path / ".gitignore").write_text("private.sh\n")
    (tmp_path / "private.sh").write_text("/Users/" + "alguien/x\n")
    assert leaks(tmp_path) == [f"{name}:2"]
