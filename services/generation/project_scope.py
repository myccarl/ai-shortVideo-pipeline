"""Separate imported delivery snapshots from the mutable generation workbench.

The conversation namespace is set with the project, before media registration.
It remains authoritative even if the payload is absent or the import flag is off.
Legacy databases need no new column or join to enforce this separation.
"""

import re

COMMERCIAL_PREFIX = "commercial:"


def is_commercial_id(project_id: str) -> bool:
    """Notification writers only have a project ID. Legacy IDs are pure hexadecimal."""
    return re.fullmatch(r"MC[0-9A-F]{14}", project_id) is not None


def is_commercial(project) -> bool:
    return (project.conversation_id or "").startswith(COMMERCIAL_PREFIX)


def require_mutable_conversation(conversation_id: str) -> None:
    if conversation_id.startswith(COMMERCIAL_PREFIX):
        raise ValueError("商业稿只能通过商家工单更新")
