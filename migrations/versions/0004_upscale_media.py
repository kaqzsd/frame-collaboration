"""Media dimensions and direct video uploads."""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"


def upgrade():
    op.add_column("artifacts", sa.Column("media_info", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("transfer_sessions", sa.Column("direction", sa.String(), nullable=False, server_default="download"))


def downgrade():
    with op.batch_alter_table("transfer_sessions") as batch:
        batch.drop_column("direction")
    with op.batch_alter_table("artifacts") as batch:
        batch.drop_column("media_info")
