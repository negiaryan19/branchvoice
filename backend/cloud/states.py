from enum import StrEnum


class JobState(StrEnum):
    QUEUED = "QUEUED"
    PLANNING = "PLANNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    RECONCILING = "RECONCILING"
