"""The wheel must ship every data file the plugin reads at runtime.

setuptools packages only the data files ``[tool.setuptools.package-data]`` names. A file it
misses is present in a checkout and in every test run, and absent from the published wheel:
``hack/reauth.html`` (#255) and ``hack/redirect.html`` (#523) were both lost that way.

These tests check the ``package-data`` patterns against the source tree. The CI ``package`` job
and ``scripts/release.sh`` check a real wheel with ``scripts/ci/check_wheel_contents.py``.
Both need a source checkout, so the module is skipped against an installed package.
"""

import ast
import importlib.util
import tomllib
from pathlib import Path

import pytest

import mlflow_oidc_auth
from mlflow_oidc_auth import hack

_PACKAGE_DIR = Path(mlflow_oidc_auth.__file__).parent
_PYPROJECT = _PACKAGE_DIR.parent / "pyproject.toml"
_CHECKER = _PACKAGE_DIR.parent / "scripts" / "ci" / "check_wheel_contents.py"

if not (_PYPROJECT.exists() and _CHECKER.exists()):
    pytest.skip("needs a source checkout: pyproject.toml and scripts/ are not installed", allow_module_level=True)


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_wheel_contents", _CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


def _packaged_files() -> set[str]:
    """Package-relative paths the ``package-data`` patterns match in the source tree."""
    patterns = tomllib.loads(_PYPROJECT.read_text())["tool"]["setuptools"]["package-data"]["mlflow_oidc_auth"]
    return {path.relative_to(_PACKAGE_DIR).as_posix() for pattern in patterns for path in _PACKAGE_DIR.glob(pattern) if path.is_file()}


def _snippet_names() -> set[str]:
    """Names passed to ``_read_snippet`` in hack.py. A non-literal argument cannot be checked, so it fails."""
    names = set()
    for node in ast.walk(ast.parse(Path(hack.__file__).read_text())):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_read_snippet":
            argument = node.args[0] if node.args else None
            assert isinstance(argument, ast.Constant) and isinstance(argument.value, str), f"line {node.lineno}: pass _read_snippet a string literal"
            names.add(argument.value)
    return names


def test_every_required_data_file_is_matched_by_package_data():
    required = checker.required_data_files(_PACKAGE_DIR)
    assert {"hack/menu.html", "hack/reauth.html", "hack/redirect.html", "db/migrations/alembic.ini"} <= required
    assert required - _packaged_files() == set()


def test_every_snippet_hack_reads_exists_and_is_packaged():
    names = _snippet_names()
    assert names, "hack.py reads no snippet: the parser no longer finds the calls"
    for name in names:
        assert (Path(hack._HACK_DIR) / name).is_file(), name
    assert {f"hack/{name}" for name in names} <= _packaged_files()


def test_allowlisted_files_exist():
    """A stale allowlist entry would hide nothing, but it would hide that the file is gone."""
    for name in checker.NOT_SHIPPED:
        assert (_PACKAGE_DIR / name).is_file(), name


def test_checker_reports_a_missing_file(tmp_path):
    import zipfile

    wheel = tmp_path / "mlflow_oidc_auth-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name in checker.required_data_files(_PACKAGE_DIR) - {"hack/redirect.html"}:
            archive.writestr(f"mlflow_oidc_auth/{name}", "")
    assert checker.missing_from_wheel(wheel, _PACKAGE_DIR) == {"hack/redirect.html"}
