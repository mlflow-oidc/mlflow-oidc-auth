"""The trace limit of an experiment grant, as the API names and describes it (issue #553)."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

#: What an experiment grant may allow on the experiment's traces (``permissions.TRACES_VALUES``).
TracesPermission = Literal["INHERIT", "READ", "NO_PERMISSIONS"]

TRACES_REQUEST = (
    "What the grant allows on the experiment's traces: INHERIT (as the experiment), READ (at most READ) or NO_PERMISSIONS (none). "
    "Left out, a new grant gets INHERIT and an existing one keeps its value. With MANAGE, only INHERIT is accepted"
)
TRACES_STORED = (
    "What the grant allows on the experiment's traces: INHERIT (as the experiment), READ (at most READ) or NO_PERMISSIONS (none). Has no effect with MANAGE"
)


class TraceLimitBody(BaseModel):
    """The trace limit field of the request bodies that create or update an experiment grant."""

    traces_permission: Optional[TracesPermission] = Field(None, description=TRACES_REQUEST)

    @model_validator(mode="before")
    @classmethod
    def _refuse_a_misspelled_limit(cls, data: Any) -> Any:
        """Other unknown fields are ignored, but a limit under a wrong name would create an unlimited grant."""
        if isinstance(data, dict):
            wrong = sorted(key for key in data if isinstance(key, str) and "trace" in key.lower() and key != "traces_permission")
            if wrong:
                raise ValueError(f"Unknown field {wrong[0]!r}; the trace limit is 'traces_permission'")
        return data
