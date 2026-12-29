from django.contrib import admin

from .models import BranchMapping, CompanyMapping


class MappingAdmin(admin.ModelAdmin):
    actions = None
    list_filter = ('active', 'executor')
    readonly_fields = ('approved_by', 'approved_at', 'version')

    def save_model(self, request, obj, form, change):
        obj.approved_by = request.user
        obj.save()


@admin.register(CompanyMapping)
class CompanyAdmin(MappingAdmin):
    list_display = ('company', 'ref', 'executor', 'active', 'approved_by', 'approved_at')


@admin.register(BranchMapping)
class BranchAdmin(MappingAdmin):
    list_display = ('branch', 'ref', 'executor', 'active', 'approved_by', 'approved_at')
