"""One reading of an artifact location.

MLflow appends its own part, such as a run's id, to an experiment's artifact location. Two kinds of
location make it lose that part when it resolves the result, and so point at a folder above or
beside the one the permission was checked for:

* an http(s) location that holds MLflow's artifact proxy route twice: MLflow serves the part of the
  path between the two;
* a local path that holds "?" or "#", on a MLflow and Python pair (MLflow 3.16 on Python 3.14) that
  cuts a path there.

Such a location is refused when a non-admin creates an experiment, and for everyone wherever MLflow
resolves one.
"""

from __future__ import annotations

import functools
from typing import Any
from urllib.parse import urlparse

from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INVALID_PARAMETER_VALUE
from mlflow.utils.file_utils import local_file_uri_to_path

from mlflow_oidc_auth.logger import get_logger

logger = get_logger()

PROXY_ROUTE = "/api/2.0/mlflow-artifacts/artifacts/"
_RESOLVER = "_get_proxied_run_artifact_destination_path"


def _is_cut_short(path: str) -> bool:
    """Whether MLflow may drop the end of a local path.

    Asked of MLflow about each character on its own, not about ``path``, whose other parts can hide
    what was dropped.
    """
    if path.startswith("file:"):
        return False  # Read as a URI, whose query MLflow keeps behind what it appends.
    return any(c in path and not local_file_uri_to_path(f"/a{c}b").endswith("b") for c in "?#")


def is_ambiguous(location: Any) -> bool:
    """Whether MLflow could resolve a location, or what it appends to it, to another folder."""
    location = str(location)
    try:
        parsed = urlparse(location)
    except ValueError:
        return True  # MLflow cannot read it either.
    if not parsed.scheme:
        return _is_cut_short(location)
    return len((parsed.path + "/").split(PROXY_ROUTE)) > 2


def _refuse() -> MlflowException:
    return MlflowException("The artifact location can be read in more than one way.", error_code=INVALID_PARAMETER_VALUE)


def install_artifact_location_check() -> None:
    """Make MLflow refuse an ambiguous location wherever it resolves one.

    Every handler that lists, reads or writes the files of a run, a logged model, a model version or
    a trace resolves a proxied location with one function and opens a local one with one class, so
    locations stored before this check are covered too.
    """
    from mlflow.server import handlers
    from mlflow.store.artifact.local_artifact_repo import LocalArtifactRepository

    resolve = getattr(handlers, _RESOLVER, None)
    if resolve is None:
        logger.error("MLflow has no %s any more; proxied artifact locations are checked only for new experiments", _RESOLVER)
    elif not getattr(resolve, "_oidc_checked", False):

        @functools.wraps(resolve)
        def checked_resolve(proxied_artifact_root, *args, **kwargs):
            if is_ambiguous(proxied_artifact_root):
                raise _refuse()
            return resolve(proxied_artifact_root, *args, **kwargs)

        checked_resolve._oidc_checked = True
        setattr(handlers, _RESOLVER, checked_resolve)

    open_folder = LocalArtifactRepository.__init__
    if not getattr(open_folder, "_oidc_checked", False):

        @functools.wraps(open_folder)
        def checked_open(self, artifact_uri, *args, **kwargs):
            if _is_cut_short(str(artifact_uri)):
                raise _refuse()
            open_folder(self, artifact_uri, *args, **kwargs)

        checked_open._oidc_checked = True
        LocalArtifactRepository.__init__ = checked_open
