"""Keep computer projects and server-side Sub2API conversations distinct."""
from alembic import op
import sqlalchemy as sa

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('projects', sa.Column('execution_mode', sa.String(), nullable=False, server_default='computer'))


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM projects WHERE execution_mode <> 'computer' LIMIT 1")).first():
        raise RuntimeError('数据库中已有直连项目，请先保留并处理这些项目，再回退执行方式字段。')
    op.drop_column('projects', 'execution_mode')
