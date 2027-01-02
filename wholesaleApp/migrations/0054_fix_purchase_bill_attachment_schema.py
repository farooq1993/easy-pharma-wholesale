from django.db import migrations


def repair_purchase_attachment_schema(apps, schema_editor):
    """
    Repair partially-created purchase attachment columns.
    Works with PostgreSQL production and SQLite CI/local databases.
    """
    connection = schema_editor.connection
    table_name = "wholesaleApp_purchaseentry"

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))
        if table_name not in tables:
            return
        description = connection.introspection.get_table_description(cursor, table_name)
        existing_columns = {column.name for column in description}
        data_column_info = next(
            (column for column in description if column.name == "bill_attachment_data"),
            None,
        )

    model = apps.get_model("wholesaleApp", "PurchaseEntry")

    # PostgreSQL needs bytea for BinaryField. SQLite uses dynamic typing and
    # accepts binary values in the existing column, so no raw PG SQL is used.
    if data_column_info is None:
        with connection.schema_editor() as editor:
            editor.add_field(model, model._meta.get_field("bill_attachment_data"))
    elif connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT udt_name
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = %s
                  AND column_name = %s
                """,
                [table_name, "bill_attachment_data"],
            )
            row = cursor.fetchone()

        if row and row[0] != "bytea":
            with connection.cursor() as cursor:
                cursor.execute(
                    '''
                    ALTER TABLE "wholesaleApp_purchaseentry"
                    ALTER COLUMN "bill_attachment_data" TYPE bytea
                    USING convert_to(COALESCE("bill_attachment_data"::text, ''), 'UTF8')
                    '''
                )

    # Add metadata fields only when missing, using backend-safe schema editor.
    for field_name in ("bill_attachment_name", "bill_attachment_content_type"):
        field = model._meta.get_field(field_name)
        if field.column not in existing_columns:
            with connection.schema_editor() as editor:
                editor.add_field(model, field)


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0053_repair_purchase_bill_attachment_columns"),
    ]

    operations = [
        migrations.RunPython(
            repair_purchase_attachment_schema,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
