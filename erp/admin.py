from django.contrib import admin

from . import models as m

admin.site.site_header = "Taheri ERP administration"


class POLineInline(admin.TabularInline):
    model = m.PurchaseOrderLine
    extra = 1


class RecipeLineInline(admin.TabularInline):
    model = m.RecipeLine
    extra = 3


class SpecParamInline(admin.TabularInline):
    model = m.SpecParameter
    extra = 3


class SOLineInline(admin.TabularInline):
    model = m.SalesOrderLine
    extra = 1


@admin.register(m.PurchaseOrder)
class POAdmin(admin.ModelAdmin):
    inlines = [POLineInline]
    list_display = ["doc_no", "supplier", "status", "order_date"]


@admin.register(m.Recipe)
class RecipeAdmin(admin.ModelAdmin):
    inlines = [RecipeLineInline]
    list_display = ["__str__", "status", "approved_by"]
    actions = ["approve"]
    readonly_fields = ["approved_by"]

    @admin.action(description="Approve selected recipes (lines must total 100%)")
    def approve(self, request, qs):
        from django.core.exceptions import ValidationError
        for r in qs:
            try:
                r.approve(request.user)
            except ValidationError as e:
                self.message_user(request, f"{r}: {e.messages[0]}", level="error")


@admin.register(m.Spec)
class SpecAdmin(admin.ModelAdmin):
    inlines = [SpecParamInline]
    list_display = ["__str__", "active"]


@admin.register(m.SalesOrder)
class SOAdmin(admin.ModelAdmin):
    inlines = [SOLineInline]


@admin.register(m.Party)
class PartyAdmin(admin.ModelAdmin):
    list_display = ["name", "kind", "approved", "active"]
    list_filter = ["kind", "approved"]


@admin.register(m.AuditLog)
class AuditAdmin(admin.ModelAdmin):
    list_display = ["at", "user", "entity", "entity_id", "action"]
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False
    def has_add_permission(self, request): return False


@admin.register(m.StockLedger)
class LedgerAdmin(admin.ModelAdmin):
    list_display = ["at", "lot", "location", "qty_kg", "txn_type", "src_doc"]
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False
    def has_add_permission(self, request): return False


for model in (m.Plant, m.Location, m.Item, m.Vehicle, m.Lot, m.Grn, m.Inspection, m.ProductionOrder,
              m.ProductionBatch, m.Dispatch, m.TallyOutbox, m.GatePass, m.Weighment):
    admin.site.register(model)
