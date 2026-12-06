"""Check that a built wheel ships every data file the plugin needs at runtime.

setuptools packages only the data files ``[tool.setuptools.package-data]`` names. A file it
misses is present in a checkout and in every test run, and absent from the published wheel:
``hack/reauth.html`` (#255) and ``hack/redirect.html`` (#523) were both lost that way.

Usage: ``python scripts/ci/check_wheel_contents.py [--require-ui] WHEEL``

The required files are the non-Python files git tracks under ``mlflow_oidc_auth/``, except the
top-level ``tests/`` and ``ui/`` directories and the ``NOT_SHIPPED`` allowlist. A new data file
therefore fails this check until it is packaged or allowlisted with a reason. ``ui/`` is the
React build output, which git does not track: ``--require-ui`` (used by ``scripts/release.sh``)
also requires ``ui/index.html``, so a release built without the frontend fails.
"""

import subprocess
import sys
import zipfile
from pathlib import Path

PACKAGE = "mlflow_oidc_auth"

# Package-relative paths that are deliberately not in the wheel, with the reason.
NOT_SHIPPED = {
    "AGENTS.md": "instructions for coding agents working in the repository",
    "db/migrations/script.py.mako": "template for `alembic revision`, a development command; never read at runtime",
}

# Top-level directories of the package that are not checked: tests are not shipped, ui/ is build output.
_EXCLUDED_TOP_LEVEL = {"tests", "ui"}

UI_ENTRY = "ui/index.html"


def _tracked_files(package_dir: Path) -> list[str]:
    """Package-relative paths git tracks, so untracked files (.DS_Store, editor swap files) are ignored."""
    output = subprocess.run(["git", "ls-files", "-z", "--", "."], cwd=package_dir, check=True, capture_output=True).stdout
    return [name for name in output.decode().split("\0") if name]


def required_data_files(package_dir: Path) -> set[str]:
    """Package-relative POSIX paths of the data files the wheel must contain.

    Parameters:
        package_dir: The ``mlflow_oidc_auth`` source directory, inside a git checkout.

    Returns:
        Every tracked non-Python file below it, outside the excluded top-level directories and the allowlist.

    Raises:
        subprocess.CalledProcessError: When ``package_dir`` is not inside a git checkout.
    """
    required = set()
    for name in _tracked_files(package_dir):
        relative = Path(name)
        if relative.suffix == ".py" or relative.parts[0] in _EXCLUDED_TOP_LEVEL or name in NOT_SHIPPED:
            continue
        required.add(relative.as_posix())
    return required


def missing_from_wheel(wheel: Path, package_dir: Path, require_ui: bool = False) -> set[str]:
    """The required data files the wheel does not contain.

    Parameters:
        wheel: The built wheel.
        package_dir: The ``mlflow_oidc_auth`` source directory it was built from.
        require_ui: Also require the React build's ``ui/index.html``.

    Returns:
        Package-relative paths that are required but absent; empty when the wheel is complete.
    """
    with zipfile.ZipFile(wheel) as archive:
        shipped = {name.removeprefix(f"{PACKAGE}/") for name in archive.namelist() if name.startswith(f"{PACKAGE}/")}
    required = required_data_files(package_dir) | ({UI_ENTRY} if require_ui else set())
    return required - shipped


def main(argv: list[str]) -> int:
    require_ui = "--require-ui" in argv
    wheels = [arg for arg in argv if arg != "--require-ui"]
    if len(wheels) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    package_dir = Path(__file__).resolve().parents[2] / PACKAGE
    missing = missing_from_wheel(Path(wheels[0]), package_dir, require_ui=require_ui)
    for name in sorted(missing):
        print(f"missing from the wheel: {PACKAGE}/{name} (add it to [tool.setuptools.package-data] or to NOT_SHIPPED)", file=sys.stderr)
    if not missing:
        print(f"{wheels[0]}: all {len(required_data_files(package_dir)) + require_ui} data files present")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
