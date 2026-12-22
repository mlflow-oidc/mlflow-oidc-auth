"""An artifact location that names MLflow's artifact proxy twice is refused, new or already stored."""

from urllib.parse import unquote

import pytest
from flask import Flask
from mlflow.exceptions import MlflowException
from mlflow.server import handlers

from mlflow_oidc_auth.artifact_locations import _RESOLVER, PROXY_ROUTE, install_artifact_location_check, is_ambiguous
from mlflow_oidc_auth.validators import validate_can_create_experiment
from mlflow_oidc_auth.validators.model_version import is_under_location

AMBIGUOUS = [
    f"http://x{PROXY_ROUTE}1{PROXY_ROUTE}",
    f"https://x{PROXY_ROUTE}1{PROXY_ROUTE.rstrip('/')}",  # complete once MLflow appends the run
    f"HTTP://x{PROXY_ROUTE}1{PROXY_ROUTE.rstrip('/')};p?q#f",
    f"http://x/prefix{PROXY_ROUTE}1/abc/artifacts{PROXY_ROUTE}2/def/artifacts",
    "http://[broken",
]
PLAIN = [
    "",
    "s3://bucket/a#b",
    "mlflow-artifacts:/1",
    f"http://x{PROXY_ROUTE}1",
    f"https://x/prefix{PROXY_ROUTE}workspaces/ws/1/",
]


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.setattr(handlers, _RESOLVER, getattr(getattr(handlers, _RESOLVER), "__wrapped__", getattr(handlers, _RESOLVER)))
    install_artifact_location_check()
    install_artifact_location_check()  # a second call changes nothing
    return getattr(handlers, _RESOLVER)


def test_mlflow_still_has_the_resolver():
    """Fails on an MLflow that renames it, where stored locations would no longer be checked."""
    assert callable(getattr(handlers, _RESOLVER))


@pytest.mark.parametrize("location", AMBIGUOUS)
def test_ambiguous_is_refused(resolver, location):
    assert is_ambiguous(location)
    with pytest.raises(MlflowException, match="more than one way"):
        resolver(location, "model.txt")
    for body in ({"name": "e", "artifact_location": location}, {"name": "e", "artifactLocation": location}):
        with Flask(__name__).test_request_context("/", method="POST", json=body):
            assert not validate_can_create_experiment("u")


@pytest.mark.parametrize("location", PLAIN)
def test_plain_is_kept(location):
    assert not is_ambiguous(location)
    with Flask(__name__).test_request_context("/", method="POST", json={"name": "e", "artifact_location": location}):
        assert validate_can_create_experiment("u")


def test_resolver_answers_as_mlflow_does(resolver):
    assert not hasattr(resolver.__wrapped__, "__wrapped__")
    for location in (f"http://x{PROXY_ROUTE}1/run/artifacts", "mlflow-artifacts:/1/run/artifacts"):
        assert resolver(location, "m.txt") == "1/run/artifacts/m.txt"
        assert resolver(location) == "1/run/artifacts"


@pytest.fixture
def cut(monkeypatch):
    """MLflow 3.16 on Python 3.14, on any pair."""
    monkeypatch.setattr("mlflow_oidc_auth.artifact_locations.local_file_uri_to_path", lambda path: unquote(path.split("?")[0].split("#")[0]))


@pytest.mark.parametrize("location", ["/data/1?q=", "/data/1#", "relative/1?x", "/data/%3F/%2E%2E/1?"])
def test_path_mlflow_cuts_short(cut, resolver, location):
    from mlflow.store.artifact.local_artifact_repo import LocalArtifactRepository

    assert is_ambiguous(location)
    with pytest.raises(MlflowException, match="more than one way"):
        LocalArtifactRepository(location + "/run/artifacts")
    with Flask(__name__).test_request_context("/", method="POST", json={"name": "e", "artifact_location": location}):
        assert not validate_can_create_experiment("u")
    assert not is_under_location("/data/1/other/artifacts", location)


def test_other_paths_are_untouched(cut, resolver, tmp_path):
    from mlflow.store.artifact.local_artifact_repo import LocalArtifactRepository

    for location in ("s3://bucket/a?b#c", "file:///data/1?q", "/data/a%3Fb"):
        assert not is_ambiguous(location)
    assert LocalArtifactRepository(str(tmp_path)).artifact_dir == str(tmp_path)


def test_real_paths_agree_with_mlflow(resolver, tmp_path):
    """Whatever this MLflow and Python do with "#", a folder is either opened whole or refused."""
    from mlflow.store.artifact.local_artifact_repo import LocalArtifactRepository

    folder = f"{tmp_path}/a#b?c"
    if is_ambiguous(folder):
        with pytest.raises(MlflowException):
            LocalArtifactRepository(folder)
    else:
        assert LocalArtifactRepository(folder).artifact_dir == folder
