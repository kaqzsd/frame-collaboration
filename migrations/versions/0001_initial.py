"""Initial platform schema. Freeze this baseline before adding future revisions."""
from alembic import op
from remote_platform.schema_v1 import Base

revision = "0001"
down_revision = None


def upgrade():
    Base.metadata.create_all(op.get_bind())


def downgrade():
    Base.metadata.drop_all(op.get_bind())
