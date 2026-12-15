# Generated migration for A6 paper format support
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("printing", "0003_printingsettings_company_identity"),
    ]

    operations = [
        migrations.AlterField(
            model_name="printingsettings",
            name="paper_format",
            field=models.CharField(
                choices=[
                    ("A4", "A4 (210 x 297 mm)"),
                    ("A5", "A5 (148 x 210 mm)"),
                    ("A6", "A6 (105 x 148 mm)"),
                    ("THERMAL_80", "Ticket 80 mm"),
                    ("THERMAL_58", "Ticket 58 mm"),
                ],
                default="THERMAL_80",
                max_length=20,
            ),
        ),
    ]
