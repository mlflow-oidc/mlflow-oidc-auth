"""The trace limit of an experiment grant, as the API names and describes it (issue #553)."""

from typing import Literal

#: What an experiment grant may allow on the experiment's traces (``permissions.TRACES_VALUES``).
TracesPermission = Literal["INHERIT", "READ", "NO_PERMISSIONS"]

TRACES_REQUEST = (
    "What the grant allows on the experiment's traces: INHERIT (as the experiment), READ (at most READ) or NO_PERMISSIONS (none). "
    "Left out, a new grant gets INHERIT and an existing one keeps its value. With MANAGE, only INHERIT is accepted"
)
TRACES_STORED = (
    "What the grant allows on the experiment's traces: INHERIT (as the experiment), READ (at most READ) or NO_PERMISSIONS (none). Has no effect with MANAGE"
)
