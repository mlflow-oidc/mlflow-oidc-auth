"""The wheel must ship every non-Python file the plugin reads at runtime.

setuptools only packages the data files ``[tool.setuptools.package-data]`` names. A file missing
from that list is present in a checkout and in every test run, and absent from the published
wheel: ``hack/reauth.html`` (#255) and ``hack/redirect.html`` (#523) were both lost that way.
"""

import re
import tomllib
from pathlib import Path

import mlflow_oidc_auth
from mlflow_oidc_auth import hack

_PACKAGE_DIR = Path(mlflow_oidc_auth.__file__).parent
_PYPROJECT = _PACKAGE_DIR.parent / "pyproject.toml"


def _packaged_files() -> set[Path]:
    patterns = tomllib.loads(_PYPROJECT.read_text())["tool"]["setuptools"]["package-data"]["mlflow_oidc_auth"]
    return {path for pattern in patterns for path in _PACKAGE_DIR.glob(pattern) if path.is_file()}


def test_every_injection_snippet_is_packaged():
    snippets = set(Path(hack._HACK_DIR).glob("*.html"))
    assert {"menu.html", "reauth.html", "redirect.html"} <= {path.name for path in snippets}
    assert snippets <= _packaged_files()


def test_every_snippet_hack_reads_is_a_packaged_file():
    """Each ``_read_snippet("<name>")`` in hack.py names a file that exists and is packaged."""
    names = set(re.findall(r'_read_snippet\("([^"]+)"\)', Path(hack.__file__).read_text()))
    assert {"menu.html", "reauth.html", "redirect.html"} <= names
    packaged = {path.relative_to(_PACKAGE_DIR).as_posix() for path in _packaged_files()}
    assert {f"hack/{name}" for name in names} <= packaged


def test_alembic_config_is_packaged():
    assert _PACKAGE_DIR / "db" / "migrations" / "alembic.ini" in _packaged_files()
