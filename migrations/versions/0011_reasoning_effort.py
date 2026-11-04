"""Per-project reasoning selection and per-reply requested effort."""
from alembic import op
import sqlalchemy as sa

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade():
    for table in ('projects', 'project_messages'):
        op.add_column(table, sa.Column('reasoning_effort', sa.String(), nullable=True))


def downgrade():
    for table in ('project_messages', 'projects'):
        with op.batch_alter_table(table) as batch:
            batch.drop_column('reasoning_effort')
