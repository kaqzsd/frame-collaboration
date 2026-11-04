"""Invite-only member accounts; keep existing guest identities and tasks."""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"


def upgrade():
    op.create_table("accounts",
                    sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), primary_key=True),
                    sa.Column("username", sa.String(), nullable=False, unique=True),
                    sa.Column("password_hash", sa.String(), nullable=False))
    op.create_table("invitations",
                    sa.Column("id", sa.String(), primary_key=True),
                    sa.Column("code_hash", sa.String(), nullable=False, unique=True),
                    sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=False),
                    sa.Column("created_at", sa.Integer(), nullable=False),
                    sa.Column("expires_at", sa.Integer(), nullable=False),
                    sa.Column("used_by", sa.String(), sa.ForeignKey("users.id")),
                    sa.Column("used_at", sa.Integer()),
                    sa.Column("revoked", sa.Boolean(), nullable=False))


def downgrade():
    op.drop_table("invitations")
    op.drop_table("accounts")
