"""Where a trace's files are, and the tags that say so.

MLflow keeps the folder of a trace's files in tags of the trace itself, and reads the files from
whatever folder the tags name. Those tags belong to MLflow: a request may not change them, and a
trace is served only from a folder of its own, ``.../traces/<trace id>/artifacts``.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Iterable, Iterator, Optional, Sequence
from urllib.parse import unquote, urlparse

from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import PERMISSION_DENIED

from mlflow_oidc_auth.artifact_locations import is_ambiguous
from mlflow_oidc_auth.logger import get_logger

logger = get_logger()

ARTIFACT_LOCATION = "mlflow.artifactLocation"
ARCHIVE_LOCATION = "mlflow.trace.archiveLocation"
SPANS_LOCATION = "mlflow.trace.spansLocation"
_ARCHIVED = "ARCHIVE_REPO"
_STORAGE_TAGS = (ARTIFACT_LOCATION, ARCHIVE_LOCATION, SPANS_LOCATION)


_FOLDED = tuple(tag.casefold() for tag in _STORAGE_TAGS)


def _readings(key: str) -> Iterator[str | tuple[int, int]]:
    """What a database may take each character of ``key`` for.

    Yields a folded ASCII character for itself, and ``(least, most)`` for a character that may stand
    for that many of any letter. Checked against the Unicode collation table MySQL builds on, for
    every character it equates with an ASCII letter or ignores.
    """
    for original in key:
        for char in unicodedata.normalize("NFKD", original):
            name, category = unicodedata.name(char, ""), unicodedata.category(char)
            if category[0] == "C":
                yield 0, 0
            elif char.isascii() and not (char == " " and original != " "):
                yield char.casefold()
            elif "LATIN" in name or "SQUARED" in name:
                yield 1, 2  # "ø", "æ", a combining "a"
            elif "GREEK" in name and category[0] == "L":
                yield 1, 1  # SQL Server may store "α" as "a"
            else:
                yield 0, 0  # Ignored by some collations, or a letter of its own, which costs nothing to skip.


def names_storage_tag(key: Any) -> bool:
    """Whether a tag key reaches one of the storage tags, in any spelling a database may take for it."""
    return key_reaches(key, _FOLDED)


def key_reaches(key: Any, targets: Iterable[str], *, prefix: bool = False) -> bool:
    """Whether a tag key is one of ``targets``, or with ``prefix`` starts with one, as a database may read it.

    Parameters:
        key: The key a request gives.
        targets: Casefolded ASCII keys.
        prefix: Whether a key that goes on after a target counts.

    MySQL and SQL Server compare keys without case, accents and invisible characters, equate letters
    that Unicode keeps apart ("ø" and "o"), and may turn one into the other when they store it.
    """
    # The lengths of each tag matched so far. They stay few, so a long key costs time in proportion.
    reached = {(tag, 0) for tag in targets}
    for reading in _readings(str(key).strip()):
        if isinstance(reading, str):
            reached = {(tag, at + 1) for tag, at in reached if tag[at : at + 1] == reading}
        else:
            least, most = reading
            reached = {(tag, at + step) for tag, at in reached for step in range(least, most + 1) if at + step <= len(tag)}
        if not reached:
            return False
        if prefix and any(at == len(tag) for tag, at in reached):
            return True
    return any(at == len(tag) for tag, at in reached)


def is_one_segment(trace_id: str) -> bool:
    """Whether a trace id is a single path segment.

    A caller chooses trace ids, so one that spans several could spell out another trace's folder.
    """
    return bool(trace_id) and "/" not in trace_id and "\\" not in trace_id and trace_id not in (".", "..")


def _is_own_folder(uri: Any, trace_id: str) -> bool:
    if not is_one_segment(trace_id):
        return False
    if is_ambiguous(uri):
        return False
    parsed = urlparse(str(uri))
    path = parsed.path if parsed.scheme else str(uri)  # a plain local path may contain "#" or "?"
    return path.endswith(f"/traces/{trace_id}/artifacts") and ".." not in unquote(path).replace("\\", "/").split("/")


def stored_in_own_folder(trace_info: Any, trace_id: str) -> bool:
    """Whether every folder a trace's tags name is the trace's own.

    Parameters:
        trace_info: The trace as MLflow stores it.
        trace_id: The id the request gave, used only when the entity carries none: a database that
            ignores case finds a trace by another spelling of its id.
    """
    tags = getattr(trace_info, "tags", None)
    if not isinstance(tags, dict):
        return False
    stored_id = str(getattr(trace_info, "trace_id", None) or trace_id)
    for tag in (ARTIFACT_LOCATION, ARCHIVE_LOCATION):
        if tag in tags and not _is_own_folder(tags[tag], stored_id):
            logger.warning("Refusing trace %r: its tag %s does not name a folder of its own (.../traces/<trace id>/artifacts)", stored_id, tag)
            return False
    return True


def trace_experiment_id(store: Any, trace_id: str) -> str:
    """The experiment of a trace, whose permission decides on the trace.

    Parameters:
        store: MLflow's tracking store.
        trace_id: The trace named by the request.

    Returns:
        The experiment id.

    Raises:
        MlflowException: The trace does not exist, or its tags name a folder that is not its own, so
            that the experiment's permission says nothing about the files MLflow would read.
    """
    info = store.get_trace_info(trace_id)
    if not stored_in_own_folder(info, trace_id):
        raise MlflowException("The trace's files are not in a folder of its own.", error_code=PERMISSION_DENIED)
    return info.experiment_id


_LOOKUP_CHUNK = 500


def experiments_of_existing_traces(store: Any, trace_ids: Sequence[str]) -> set[str]:
    """The experiments of those of ``trace_ids`` that exist.

    Raises:
        MlflowException: One of the traces has files outside a folder of its own.
    """
    chunks = (trace_ids[i : i + _LOOKUP_CHUNK] for i in range(0, len(trace_ids), _LOOKUP_CHUNK))
    infos = [info for chunk in chunks for info in store.batch_get_trace_infos(chunk)]
    if not all(stored_in_own_folder(info, info.trace_id) for info in infos):
        raise MlflowException("A trace's files are not in a folder of its own.", error_code=PERMISSION_DENIED)
    return {str(info.experiment_id) for info in infos}


def tags_leave_storage_alone(tags: Iterable[tuple], current: Optional[dict] = None, *, mlflow_drops: bool = False) -> bool:
    """Whether the tags of a write leave the trace's storage tags as they are.

    Parameters:
        tags: The (key, value) pairs written.
        current: The tags the trace has now. Older clients send them all back when they end a trace.
        mlflow_drops: MLflow itself leaves out the storage tags of this write, by their exact key.

    Returns:
        False when a pair would change where MLflow looks for the trace's files.
    """
    for key, value in tags:
        if not names_storage_tag(key):
            continue
        if key in _STORAGE_TAGS and (mlflow_drops or (current is not None and key in current and current[key] == value)):
            continue
        return False
    return True


def mlflow_drops_storage_tags() -> bool:
    """Whether this MLflow leaves the storage tags out of the traces that clients start and end (3.18)."""
    from mlflow.server import handlers

    return hasattr(handlers, "_drop_blocked_trace_tags")


def new_trace_tags_permitted(tags: Iterable[tuple]) -> bool:
    """Whether a new trace may carry ``tags``: none that claims the trace is archived.

    Its artifact location needs no check: MLflow writes its own over it.
    """
    ours = [(k, v) for k, v in tags if k != ARTIFACT_LOCATION and not (k == SPANS_LOCATION and v != _ARCHIVED)]
    return tags_leave_storage_alone(ours, mlflow_drops=mlflow_drops_storage_tags())
