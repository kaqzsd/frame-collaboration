"""Persist selected generation settings without changing existing tasks."""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"


def upgrade():
    op.add_column("jobs", sa.Column("generation_parameters", sa.JSON(), nullable=False, server_default="{}"))
    op.get_bind().exec_driver_sql("""UPDATE jobs SET generation_parameters = CASE
        WHEN workflow_id = 'h3-i2v' THEN '{"aspect_ratio":"9:16","megapixels":0.4,"duration":8}'
        ELSE '{"aspect_ratio":"16:9","megapixels":0.4,"duration":5}' END""")


def downgrade():
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("generation_parameters")
