"""Read view exposing only presence flags for free-text assembly fields."""

from django.db import models


class AssemblyPresence(models.Model):
    id = models.BigIntegerField(primary_key=True)
    basis_present = models.BooleanField()
    terms_present = models.BooleanField()

    class Meta:
        managed = False
        app_label = "agent_read"
        db_table = "agent_assembly_presence"
