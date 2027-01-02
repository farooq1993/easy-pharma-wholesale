from django.db import migrations, models


def ensure_purchase_attachment_columns(apps, schema_editor):
    """
    Repair production databases where migration 0052 was recorded/applied
    without all three attachment columns being present.
    This is safe whether none, some, or all columns already exist.
    """
    table_name = "wholesaleApp_purchaseentry"
    connection = schema_editor.connection

    with connection.cursor() as cursor:
        existing_tables = set(connection.introspection.table_names(cursor))
        if table_name not in existing_tables:
            return
        description = connection.introspection.get_table_description(cursor, table_name)
        existing_columns = {column.name for column in description}

    model = apps.get_model("wholesaleApp", "PurchaseEntry")
    fields = (
        model._meta.get_field("bill_attachment_data"),
        model._meta.get_field("bill_attachment_name"),
        model._meta.get_field("bill_attachment_content_type"),
    )

    for field in fields:
        if field.column in existing_columns:
            continue
        # Use the active database backend's schema editor for correct SQL.
        with connection.schema_editor() as editor:
            editor.add_field(model, field)


class Migration(migrations.Migration):

    dependencies = [
        ("wholesaleApp", "0052_purchaseentry_bill_attachment"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(
                    ensure_purchase_attachment_columns,
                    reverse_code=migrations.RunPython.noop,
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="purchaseentry",
                    name="bill_attachment_data",
                    field=models.BinaryField(blank=True, null=True, verbose_name="Supplier Bill Data"),
                ),
                migrations.AddField(
                    model_name="purchaseentry",
                    name="bill_attachment_name",
                    field=models.CharField(blank=True, default="", max_length=255),
                ),
                migrations.AddField(
                    model_name="purchaseentry",
                    name="bill_attachment_content_type",
                    field=models.CharField(blank=True, default="", max_length=100),
                ),
            ],
        ),
    ]
