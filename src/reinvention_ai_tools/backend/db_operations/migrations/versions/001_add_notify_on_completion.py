"""add notify_on_completion column to tool_registry

Revision ID: 001_add_notify_on_completion
Revises:
Create Date: 2026-06-01

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision: str = "001_add_notify_on_completion"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Fresh deploys create tool_registry via create_all in env.py (before migrations),
    # with notify_on_completion already on the model. Only alter existing tables.
    conn = op.get_bind()
    inspector = inspect(conn)
    if "tool_registry" not in inspector.get_table_names():
        return

    columns = [col["name"] for col in inspector.get_columns("tool_registry")]

    if "notify_on_completion" not in columns:
        op.add_column(
            "tool_registry",
            sa.Column(
                "notify_on_completion",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )

    # Set notify_on_completion = true for claude skills and generate summary v1.0.0
    op.execute(
        """
        UPDATE tool_registry
        SET notify_on_completion = true
        WHERE (tool_id = 'tools.rfp.generatePresentationClaudeSkills' AND version = '1.0.0')
           OR (tool_id = 'tools.rfp.generateSummary' AND version = '1.0.0')
        """
    )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = inspect(conn)
    if "tool_registry" not in inspector.get_table_names():
        return

    columns = [col["name"] for col in inspector.get_columns("tool_registry")]
    if "notify_on_completion" in columns:
        op.drop_column("tool_registry", "notify_on_completion")
