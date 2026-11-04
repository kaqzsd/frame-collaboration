"""Computer ownership, scoped sharing, pairing and honest connection presence."""
from alembic import op
import sqlalchemy as sa

revision = '0009'
down_revision = '0008'


def upgrade():
    for column in (
        'owner_id VARCHAR REFERENCES users(id)',
        'accepting BOOLEAN NOT NULL DEFAULT 1',
        'connected_at INTEGER NOT NULL DEFAULT 0',
        'reported_at INTEGER NOT NULL DEFAULT 0',
        "runner_state VARCHAR NOT NULL DEFAULT 'never_connected'",
    ):
        op.execute(sa.text('ALTER TABLE project_executors ADD COLUMN ' + column))
    op.execute(sa.text('ALTER TABLE project_members ADD COLUMN can_host BOOLEAN NOT NULL DEFAULT 0'))
    for column in ('created_by VARCHAR REFERENCES users(id)', 'can_host BOOLEAN NOT NULL DEFAULT 0',
                   'daily_limit INTEGER NOT NULL DEFAULT 0'):
        op.execute(sa.text('ALTER TABLE project_invites ADD COLUMN ' + column))
    op.create_table('project_grants',
        sa.Column('executor_id', sa.String(), sa.ForeignKey('project_executors.id'), primary_key=True),
        sa.Column('user_id', sa.String(), sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('daily_limit', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False))
    op.create_table('project_usage',
        sa.Column('executor_id', sa.String(), sa.ForeignKey('project_executors.id'), primary_key=True),
        sa.Column('user_id', sa.String(), sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('day', sa.Integer(), primary_key=True),
        sa.Column('rounds', sa.Integer(), nullable=False))
    op.create_table('project_pairings',
        sa.Column('code_hash', sa.String(), primary_key=True),
        sa.Column('executor_id', sa.String(), sa.ForeignKey('project_executors.id'), nullable=False),
        sa.Column('expires_at', sa.Integer(), nullable=False),
        sa.Column('nonce_hash', sa.String()),
        sa.Column('revoked', sa.Boolean(), nullable=False))
    op.create_index('ix_project_pairings_executor_id', 'project_pairings', ['executor_id'])
    # Existing admin-created computers remain with the site administrator.
    op.execute(sa.text("UPDATE project_executors SET owner_id=(SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1), connected_at=last_seen, runner_state=CASE WHEN last_seen>0 THEN 'stopped' ELSE 'never_connected' END"))
    op.execute(sa.text("UPDATE project_invites SET created_by=(SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1)"))
    # Preserve both current and historical computer assignments. New grants are explicit thereafter.
    op.execute(sa.text('''INSERT INTO project_grants (executor_id,user_id,active,daily_limit,created_at)
        SELECT executor_id,user_id,1,0,MIN(created_at) FROM (
            SELECT executor_id,user_id,created_at FROM project_members WHERE executor_id IS NOT NULL
            UNION ALL SELECT executor_id,user_id,created_at FROM projects WHERE executor_id IS NOT NULL
        ) GROUP BY executor_id,user_id'''))


def downgrade():
    raise RuntimeError('保留电脑归属、分享授权和使用记录；仅按已验证的完整备份方案恢复。')
