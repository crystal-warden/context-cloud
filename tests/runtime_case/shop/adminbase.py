from django.contrib import admin


class StampedAdmin(admin.ModelAdmin):
    list_display = ("stamp",)
    readonly_fields = ("stamp",)
    actions = ["archive"]

    def get_queryset(self, request):
        return super().get_queryset(request)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_changelist(self, request, **kwargs):
        return None

    def __repr__(self):
        return "stamped"

    @admin.display(description="Stamp")
    def stamp(self, obj):
        return "s"

    @admin.action(description="Archive")
    def archive(self, request, queryset):
        return None

    def housekeeping(self):
        return None
