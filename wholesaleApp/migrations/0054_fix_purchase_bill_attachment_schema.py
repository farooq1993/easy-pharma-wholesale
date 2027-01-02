from django.db import migrations


def repair_purchase_attachment_schema(apps, schema_editor):
    """
    Bring the purchase attachment columns in line with PurchaseEntry:
    bill_attachment_data must be PostgreSQL bytea (BinaryField), and the
    filename/content-type columns must exist. Preserve any legacy text bytes.
    """
    connection = schema_editor.connection
    table_name = "wholesaleApp_purchaseentry"

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))
        if table_name not in tables:
            return

        cursor.execute(
            """
            SELECT column_name, data_type, udt_name
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = %s
            """,
            [table_name],
        )
        columns = {row[0]: {"data_type": row[1], "udt_name": row[2]} for row in cursor.fetchall()}

    model = apps.get_model("wholesaleApp", "PurchaseEntry")

    # The production database currently has this column as varchar(255),
    # while Django BinaryField requires PostgreSQL bytea.
    data_column = "bill_attachment_data"
    if data_column not in columns:
        with connection.schema_editor() as editor:
            editor.add_field(model, model._meta.get_field(data_column))
    elif connection.vendor == "postgresql" and columns[data_column]["udt_name"] != "bytea":
        with connection.cursor() as cursor:
            cursor.execute(
                '''
                ALTER TABLE "wholesaleApp_purchaseentry"
                ALTER COLUMN "bill_attachment_data" TYPE bytea
                USING convert_to(COALESCE("bill_attachment_data"::text, ''), 'UTF8')
                '''
            )

    # Add the metadata fields if an earlier partial migration omitted them.
    with connection.cursor() as cursor:
        description = connection.introspection.get_table_description(cursor, table_name)
        existing_columns = {column.name for column in description}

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
