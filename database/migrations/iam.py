"""Create IAM tables before ORM bootstrap when users is a cross-schema view.

For a physical (or new) users table the normal Base.metadata.create_all path
handles the whole dependency graph. No data or built-in roles are rewritten.
"""

from sqlalchemy import Column, Integer, MetaData, Table

from database.migrations.view_backed_user_permissions import resolve_view_backed_users_table
from iam.models import IAM_TABLES


def _iam_tables_for_schema(schema: str) -> tuple[MetaData, list[Table]]:
    metadata = MetaData()
    # FK resolution only; never include this stub in the tables being created.
    Table("users", metadata, Column("id", Integer, primary_key=True), schema=schema)

    def referred_schema(_table, _new_schema, constraint, old_schema):
        return schema if constraint.referred_table.name == "users" else old_schema

    tables = [table.to_metadata(metadata, referred_schema_fn=referred_schema) for table in IAM_TABLES]
    return metadata, tables


async def ensure_iam_user_view_tables(connection) -> None:
    target = await resolve_view_backed_users_table(connection)
    if target:
        metadata, tables = _iam_tables_for_schema(target[0])
        await connection.run_sync(metadata.create_all, tables=tables, checkfirst=True)
