from django.db import migrations


class Migration(migrations.Migration):
    """
    Both 0047 migrations contain the same tenant-field state changes.
    This merge migration joins their graph branches without changing the
    database schema, so Django has one migration leaf.
    """

    dependencies = [
        ("wholesaleApp", "0047_align_industry_tenant_fields"),
        ("wholesaleApp", "0047_alter_industryprofile_tenant_and_more"),
    ]

    operations = []
