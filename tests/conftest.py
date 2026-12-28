import os
import subprocess
from pathlib import Path

import pytest

import rust_version  # noqa: F401 - first, because the tests import what it replaces

SRC = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def checkout(tmp_path_factory):
    """Clone a sample project at a tag into a temporary folder, once per session."""
    made = {}

    def get(name: str, tag: str) -> Path:
        if (name, tag) not in made:
            if not (SRC / name).is_dir():
                pytest.fail(f"{name} should sit next to canopy in {SRC}")
            folder = tmp_path_factory.mktemp(tag) / name
            subprocess.run(["git", "clone", "-q", "--branch", tag, SRC / name, folder],
                           check=True, capture_output=True)
            made[name, tag] = folder
        return made[name, tag]

    return get


@pytest.fixture(scope="session")
def tool_env():
    """The environment, with rustup's default folder on PATH if it exists."""
    env = dict(os.environ)
    env["PATH"] += f":{Path.home()}/.cargo/bin"
    return env
