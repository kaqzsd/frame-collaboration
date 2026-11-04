"""Ordered reference images; existing single-input jobs stay unchanged."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"


def upgrade():
    op.add_column("jobs", sa.Column("input_ids", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("input_ids")
