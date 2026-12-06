"""P12: Milestones become editable.

- milestones.version (lost-update protection, as on Scores and Issues) and updated_at (the app's write time, so
  the clock resumes after a Milestone edit too)
- rocks.updated_at: when one of its Milestones last changed (its computed status may have moved)
- the app role may UPDATE exactly the Milestone fields a user edits (never rock_id or id), and rocks.updated_at.
  That one Rock column is also what lets the role row-lock a Rock: Postgres requires an UPDATE right on some
  column for SELECT … FOR NO KEY UPDATE, and a Milestone edit and Make it an Issue serialise on that lock.
- the audit trail knows the new entity and action

Revision ID: 0010_editable_milestones
Revises: 0009_app_role
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_editable_milestones"
down_revision: Union[str, None] = "0009_app_role"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLE = "l10_app"
MILESTONE_COLUMNS = "title, due_date, done, version, updated_at"
OLD_ACTIONS = (
    "issue.created", "issue.raised", "issue.priority_changed", "issue.solved",
    "todo.created", "todo.done", "todo.undone", "score.set",
    "meeting.started", "meeting.joined", "meeting.advanced", "meeting.rated", "meeting.ended",
)
OLD_ENTITIES = ("issue", "todo", "score", "meeting")


def _audit_checks(actions, entities) -> None:
    op.drop_constraint("audit_action_known", "audit_events", type_="check")
    op.drop_constraint("audit_entity_type_valid", "audit_events", type_="check")
    op.create_check_constraint("audit_action_known", "audit_events", f"action IN ({', '.join(map(repr, actions))})")
    op.create_check_constraint("audit_entity_type_valid", "audit_events",
                               f"entity_type IN ({', '.join(map(repr, entities))})")


def upgrade() -> None:
    op.add_column("milestones", sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")))
    op.add_column("milestones", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("rocks", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(f"GRANT UPDATE ({MILESTONE_COLUMNS}) ON milestones TO {ROLE}")
    op.execute(f"GRANT UPDATE (updated_at) ON rocks TO {ROLE}")
    _audit_checks((*OLD_ACTIONS, "milestone.updated"), (*OLD_ENTITIES, "milestone"))


def downgrade() -> None:
    # events about Milestones can't be removed (append-only), so a downgrade with any of them fails here, loudly
    _audit_checks(OLD_ACTIONS, OLD_ENTITIES)
    op.execute(f"REVOKE UPDATE (updated_at) ON rocks FROM {ROLE}")
    op.execute(f"REVOKE UPDATE ({MILESTONE_COLUMNS}) ON milestones FROM {ROLE}")
    op.drop_column("rocks", "updated_at")
    op.drop_column("milestones", "updated_at")
    op.drop_column("milestones", "version")
