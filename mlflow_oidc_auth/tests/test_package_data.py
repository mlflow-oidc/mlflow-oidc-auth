"""The wheel must ship every data file the plugin reads at runtime.

setuptools packages only the data files ``[tool.setuptools.package-data]`` names. A file it
misses is present in a checkout and in every test run, and absent from the published wheel:
``hack/reauth.html`` (#255) and ``hack/redirect.html`` (#523) were both lost that way.

These tests check the ``package-data`` patterns against the source tree with ``pathlib`` globs,
which approximate setuptools' expansion: they give a fast local signal, not proof. The CI
"Wheel contents" job and ``scripts/release.sh`` check a real wheel with
``scripts/ci/check_wheel_contents.py``. Both need a git checkout, so the module is skipped
against an installed package.
"""

import ast
import shutil
import subprocess
import importlib.util
import tomllib
import zipfile
from unittest.mock import patch
from pathlib import Path

import pytest

import mlflow_oidc_auth
from mlflow_oidc_auth import hack

_PACKAGE_DIR = Path(mlflow_oidc_auth.__file__).parent
_PYPROJECT = _PACKAGE_DIR.parent / "pyproject.toml"
_CHECKER = _PACKAGE_DIR.parent / "scripts" / "ci" / "check_wheel_contents.py"


def _in_git_work_tree() -> bool:
    if not shutil.which("git"):
        return False
    result = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=_PACKAGE_DIR, capture_output=True, text=True)
    return result.returncode == 0 and result.stdout.strip() == "true"


if not (_PYPROJECT.exists() and _CHECKER.exists() and _in_git_work_tree()):
    pytest.skip("needs a git checkout: pyproject.toml and scripts/ are not installed, or git cannot read the tree", allow_module_level=True)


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


class _EveryFlagOn:
    """A config stand-in on which every setting is true, so ``enabled_snippets`` lists them all, including future ones."""

    def __getattr__(self, name):
        return True


def _snippet_names() -> set[str]:
    """Every snippet hack.py can inject: those any configuration enables, and any read by literal name."""
    with patch.object(hack, "config", _EveryFlagOn()):
        names = set(hack.enabled_snippets())
    for node in ast.walk(ast.parse(Path(hack.__file__).read_text())):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_read_snippet":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                names.add(node.args[0].value)
    return names


def test_every_required_data_file_is_matched_by_package_data():
    required = checker.required_data_files(_PACKAGE_DIR)
    assert {"hack/menu.html", "hack/reauth.html", "hack/redirect.html", "db/migrations/alembic.ini"} <= required
    assert required - _packaged_files() == set()


def test_every_snippet_hack_reads_exists_and_is_packaged():
    names = _snippet_names()
    assert {"menu.html", "reauth.html", "redirect.html"} <= names
    for name in names:
        assert (Path(hack._HACK_DIR) / name).is_file(), name
    assert {f"hack/{name}" for name in names} <= _packaged_files()


def test_allowlisted_files_exist():
    """A stale allowlist entry would hide nothing, but it would hide that the file is gone."""
    for name in checker.NOT_SHIPPED:
        assert (_PACKAGE_DIR / name).is_file(), name


def _wheel(tmp_path, names):
    wheel = tmp_path / "mlflow_oidc_auth-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name in names:
            archive.writestr(f"mlflow_oidc_auth/{name}", "")
    return wheel


def test_checker_reports_a_missing_file(tmp_path):
    wheel = _wheel(tmp_path, checker.required_data_files(_PACKAGE_DIR) - {"hack/redirect.html"})
    assert checker.missing_from_wheel(wheel, _PACKAGE_DIR) == {"hack/redirect.html"}


def test_checker_requires_the_ui_only_when_asked(tmp_path):
    wheel = _wheel(tmp_path, checker.required_data_files(_PACKAGE_DIR))
    assert checker.missing_from_wheel(wheel, _PACKAGE_DIR) == set()
    assert checker.missing_from_wheel(wheel, _PACKAGE_DIR, require_ui=True) == {"ui/index.html"}


def test_checker_ignores_untracked_files(tmp_path):
    """Untracked files such as .DS_Store are never shipped and must not be required."""
    package_dir = tmp_path / "mlflow_oidc_auth"
    (package_dir / "hack").mkdir(parents=True)
    (package_dir / "hack" / "tracked.html").write_text("")
    (package_dir / "hack" / ".DS_Store").write_text("")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "mlflow_oidc_auth/hack/tracked.html"], check=True)
    assert checker.required_data_files(package_dir) == {"hack/tracked.html"}


def test_only_the_top_level_tests_and_ui_are_excluded(monkeypatch):
    """A data directory named ``ui`` or ``tests`` deeper in the package is still checked."""
    tracked = ["routers/ui/page.html", "x/tests/fixture.json", "tests/fixture.json", "ui/index.html", "AGENTS.md", "app.py"]
    monkeypatch.setattr(checker, "_tracked_files", lambda package_dir: tracked)
    assert checker.required_data_files(_PACKAGE_DIR) == {"routers/ui/page.html", "x/tests/fixture.json"}
