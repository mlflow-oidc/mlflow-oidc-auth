"""Check that a built wheel ships every data file the plugin needs at runtime.

setuptools packages only the data files ``[tool.setuptools.package-data]`` names. A file it
misses is present in a checkout and in every test run, and absent from the published wheel:
``hack/reauth.html`` (#255) and ``hack/redirect.html`` (#523) were both lost that way.

Usage: ``python scripts/ci/check_wheel_contents.py dist/mlflow_oidc_auth-*.whl``

The required files are every non-Python file under ``mlflow_oidc_auth/`` except tests, the
React build output in ``ui/`` (generated, checked by the release build itself) and the
``NOT_SHIPPED`` allowlist. A new data file therefore fails this check until it is packaged or
allowlisted with a reason.
"""

import sys
import zipfile
from pathlib import Path

PACKAGE = "mlflow_oidc_auth"

# Package-relative paths that are deliberately not in the wheel, with the reason.
NOT_SHIPPED = {
    "AGENTS.md": "instructions for coding agents working in the repository",
    "db/migrations/script.py.mako": "template for `alembic revision`, a development command; never read at runtime",
}

_EXCLUDED_DIRS = {"tests", "ui", "__pycache__"}


def required_data_files(package_dir: Path) -> set[str]:
    """Package-relative POSIX paths of the data files the wheel must contain.

    Parameters:
        package_dir: The ``mlflow_oidc_auth`` source directory.

    Returns:
        Every non-Python file below it, outside the excluded directories and the allowlist.
    """
    required = set()
    for path in package_dir.rglob("*"):
        relative = path.relative_to(package_dir)
        if not path.is_file() or path.suffix in {".py", ".pyc"} or _EXCLUDED_DIRS & set(relative.parts[:-1]):
            continue
        if relative.as_posix() not in NOT_SHIPPED:
            required.add(relative.as_posix())
    return required


def missing_from_wheel(wheel: Path, package_dir: Path) -> set[str]:
    """The required data files the wheel does not contain.

    Parameters:
        wheel: The built wheel.
        package_dir: The ``mlflow_oidc_auth`` source directory it was built from.

    Returns:
        Package-relative paths that are required but absent; empty when the wheel is complete.
    """
    with zipfile.ZipFile(wheel) as archive:
        shipped = {name.removeprefix(f"{PACKAGE}/") for name in archive.namelist() if name.startswith(f"{PACKAGE}/")}
    return required_data_files(package_dir) - shipped


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    package_dir = Path(__file__).resolve().parents[2] / PACKAGE
    missing = missing_from_wheel(Path(argv[0]), package_dir)
    for name in sorted(missing):
        print(f"missing from the wheel: {PACKAGE}/{name} (add it to [tool.setuptools.package-data] or to NOT_SHIPPED)", file=sys.stderr)
    if not missing:
        print(f"{argv[0]}: all {len(required_data_files(package_dir))} data files present")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
