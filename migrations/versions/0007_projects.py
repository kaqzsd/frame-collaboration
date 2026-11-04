"""Invite-only project collaboration, independent of generation jobs."""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'


def upgrade():
    op.create_table('project_members',
        sa.Column('user_id', sa.String(), sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False))
    op.create_table('project_invites',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('code_hash', sa.String(), nullable=False, unique=True),
        sa.Column('label', sa.String(), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.Column('expires_at', sa.Integer(), nullable=False),
        sa.Column('used_by', sa.String(), sa.ForeignKey('users.id')),
        sa.Column('revoked', sa.Boolean(), nullable=False))
    op.create_table('projects',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('user_id', sa.String(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('title', sa.String(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('brief', sa.Text(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('idem_key', sa.String(), nullable=False),
        sa.Column('request_hash', sa.String(), nullable=False),
        sa.Column('claim_hash', sa.String(), unique=True),
        sa.Column('claim_active', sa.Boolean(), nullable=False),
        sa.Column('lease_until', sa.Integer(), nullable=False),
        sa.Column('input_seq', sa.Integer(), nullable=False),
        sa.Column('cancel_requested', sa.Boolean(), nullable=False),
        sa.Column('finish_hash', sa.String()),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.Column('updated_at', sa.Integer(), nullable=False),
        sa.UniqueConstraint('user_id', 'idem_key'))
    op.create_index('ix_projects_user_id', 'projects', ['user_id'])
    op.create_index('ix_projects_status', 'projects', ['status'])
    op.create_table('project_messages',
        sa.Column('seq', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('project_id', sa.String(), sa.ForeignKey('projects.id'), nullable=False),
        sa.Column('author', sa.String(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('idem_key', sa.String()),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.UniqueConstraint('project_id', 'idem_key'))
    op.create_index('ix_project_messages_project_id', 'project_messages', ['project_id'])
    op.create_table('project_files',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('project_id', sa.String(), sa.ForeignKey('projects.id'), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('run_hash', sa.String()),
        sa.Column('published', sa.Boolean(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.String(), nullable=False),
        sa.Column('idem_key', sa.String(), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.UniqueConstraint('project_id', 'idem_key'))
    op.create_index('ix_project_files_project_id', 'project_files', ['project_id'])


def downgrade():
    for table in ['project_files', 'project_messages', 'projects', 'project_invites', 'project_members']:
        op.drop_table(table)
