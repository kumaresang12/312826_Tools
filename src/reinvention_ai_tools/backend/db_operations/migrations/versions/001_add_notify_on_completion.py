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
    # Check if column already exists (handles environments where it was added manually)
    conn = op.get_bind()
    inspector = inspect(conn)
    columns = [col["name"] for col in inspector.get_columns("tool_registry")]

    if "notify_on_completion" not in columns:
        # Add the notify_on_completion column with default false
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
    op.drop_column("tool_registry", "notify_on_completion")
