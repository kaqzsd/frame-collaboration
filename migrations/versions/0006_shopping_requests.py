"""Member-only shopping requests, independent of GPU jobs."""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'


def upgrade():
    op.create_table('shopping_requests',
        sa.Column('id', sa.String(), primary_key=True),
        sa.Column('user_id', sa.String(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('idem_key', sa.String(), nullable=False),
        sa.Column('request_hash', sa.String(), nullable=False),
        sa.Column('items', sa.JSON(), nullable=False),
        sa.Column('contact', sa.String(), nullable=False),
        sa.Column('delivery', sa.String(), nullable=False),
        sa.Column('address', sa.Text(), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.Column('updated_at', sa.Integer(), nullable=False),
        sa.UniqueConstraint('user_id', 'idem_key'))
    op.create_index('ix_shopping_requests_user_id', 'shopping_requests', ['user_id'])


def downgrade():
    op.drop_table('shopping_requests')
