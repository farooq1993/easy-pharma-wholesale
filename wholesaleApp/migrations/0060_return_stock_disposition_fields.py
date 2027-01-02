from django.db import migrations


class Migration(migrations.Migration):
    # The fields in this migration were already added by 0059 as part of
    # the complete credit-note schema. Keep this migration as a no-op so
    # databases that have recorded 0060 in test environments remain aligned.
    dependencies = [
        ("wholesaleApp", "0059_gst_credit_note_workflow"),
    ]

    operations = []
