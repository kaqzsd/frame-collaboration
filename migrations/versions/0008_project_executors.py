"""Scope invitations, members and projects to a separately authenticated execution computer."""
from alembic import op
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'


def upgrade():
    op.create_table('project_executors',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('label', sa.String(), nullable=False),
        sa.Column('token_hash', sa.String(), nullable=False, unique=True),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('last_seen', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False))
    # Nullable references preserve all existing work in the original owner's queue.
    for table in ('project_members', 'project_invites', 'projects'):
        op.execute(sa.text(f'ALTER TABLE {table} ADD COLUMN executor_id VARCHAR REFERENCES project_executors(id)'))
    op.create_index('ix_projects_executor_id', 'projects', ['executor_id'])


def downgrade():
    raise RuntimeError('保留任务与凭据归属；回退请使用已验证的发布前数据库备份，不自动丢弃执行范围。')
