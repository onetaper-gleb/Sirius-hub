"""Add saved news for each user.

Revision ID: c7f0a8d1b234
Revises: 9c4f1d2e3a4b
"""

import sqlalchemy as sa

from alembic import op

revision = "c7f0a8d1b234"
down_revision = "9c4f1d2e3a4b"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "favorite_news",
        sa.Column(
            "user_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "news_id",
            sa.String(),
            sa.ForeignKey("news.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("favorite_news")
