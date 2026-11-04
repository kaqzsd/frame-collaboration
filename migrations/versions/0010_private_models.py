"""Private conversations, approval-first invitations and discovered model choices."""
from alembic import op
import sqlalchemy as sa

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('project_executors', sa.Column('models_json', sa.Text(), nullable=False, server_default='[]'))
    op.add_column('project_executors', sa.Column('models_at', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('project_invites', sa.Column('require_approval', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('projects', sa.Column('selected_model', sa.String(), nullable=True))
    op.add_column('project_messages', sa.Column('model', sa.String(), nullable=True))


def downgrade():
    for table, columns in [('project_messages', ['model']), ('projects', ['selected_model']),
                           ('project_invites', ['require_approval']), ('project_executors', ['models_at', 'models_json'])]:
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.drop_column(column)
