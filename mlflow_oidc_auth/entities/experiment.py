from dataclasses import dataclass
from typing import Optional

from mlflow_oidc_auth.permissions import TRACES_INHERIT, grant_trace_level

from ._base import PermissionBase, RegexPermissionBase


class _TraceLimited:
    """An experiment grant that may limit the experiment's traces (issue #553)."""

    permission: str
    traces_permission: str = TRACES_INHERIT
    #: Set on a grant standing for several (a user's groups): the trace level they add up to.
    folded_trace_level: Optional[str] = None

    @property
    def trace_level(self) -> str:
        """The permission this grant gives on the experiment's traces."""
        return self.folded_trace_level or grant_trace_level(self.permission, self.traces_permission)


class ExperimentPermission(_TraceLimited, PermissionBase):
    def __init__(self, experiment_id, permission, user_id=None, group_id=None, traces_permission=TRACES_INHERIT):
        super().__init__(instance=experiment_id, permission=permission, user_id=user_id, group_id=group_id)
        self.traces_permission = traces_permission

    @property
    def experiment_id(self):
        return self.instance

    def to_json(self):
        d = super().to_json()
        d["experiment_id"] = d.pop("instance")
        d["traces_permission"] = self.traces_permission
        return d

    @classmethod
    def from_json(cls, d):
        user_id = d.get("user_id")
        group_id = d.get("group_id")
        if user_id is not None:
            try:
                user_id = int(user_id)
            except (TypeError, ValueError):
                raise ValueError("user_id must be an integer")
        if group_id is not None:
            try:
                group_id = int(group_id)
            except (TypeError, ValueError):
                raise ValueError("group_id must be an integer")
        return cls(
            experiment_id=d["experiment_id"],
            permission=d["permission"],
            user_id=user_id,
            group_id=group_id,
            traces_permission=d.get("traces_permission"),
        )


@dataclass(init=False)
class ExperimentGroupRegexPermission(_TraceLimited, RegexPermissionBase):
    def __init__(self, id_, regex, priority, group_id, permission, traces_permission=TRACES_INHERIT):
        super().__init__(
            id=id_,
            regex=regex,
            priority=priority,
            permission=permission,
            group_id=group_id,
        )
        self.traces_permission = traces_permission

    def to_json(self) -> dict:
        return {**super().to_json(), "traces_permission": self.traces_permission}

    @classmethod
    def from_json(cls, dictionary: dict) -> "ExperimentGroupRegexPermission":
        group_id = dictionary.get("group_id")
        if group_id is not None:
            try:
                group_id = int(group_id)
            except (TypeError, ValueError):
                raise ValueError("group_id must be an integer")
        return cls(
            id_=dictionary["id"],
            regex=dictionary["regex"],
            priority=dictionary["priority"],
            group_id=group_id,
            permission=dictionary["permission"],
            traces_permission=dictionary.get("traces_permission"),
        )


@dataclass(init=False)
class ExperimentRegexPermission(_TraceLimited, RegexPermissionBase):
    def __init__(self, id_, regex, priority, user_id=None, permission=None, traces_permission=TRACES_INHERIT):
        super().__init__(
            id=id_,
            regex=regex,
            priority=priority,
            permission=permission,
            user_id=user_id,
        )
        self.traces_permission = traces_permission

    def to_json(self) -> dict:
        return {**super().to_json(), "traces_permission": self.traces_permission}

    @classmethod
    def from_json(cls, dictionary: dict) -> "ExperimentRegexPermission":
        user_id = dictionary.get("user_id")
        if user_id is not None:
            try:
                user_id = int(user_id)
            except (TypeError, ValueError):
                raise ValueError("user_id must be an integer")
        return cls(
            id_=dictionary["id"],
            regex=dictionary["regex"],
            priority=dictionary["priority"],
            user_id=user_id,
            permission=dictionary.get("permission"),
            traces_permission=dictionary.get("traces_permission"),
        )
