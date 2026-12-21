from decimal import Decimal

from django import forms

from . import models as m


class ReceiveForm(forms.Form):
    supplier = forms.ModelChoiceField(m.Party.objects.filter(kind="supplier", approved=True, active=True))
    po = forms.ModelChoiceField(m.PurchaseOrder.objects.filter(status__in=["approved", "partial"]), required=False, label="Purchase order")
    item = forms.ModelChoiceField(m.Item.objects.filter(item_type="raw", active=True), label="Material")
    vehicle_reg = forms.CharField(max_length=20, label="Vehicle no.")
    driver = forms.CharField(max_length=80, required=False)
    supplier_batch = forms.CharField(max_length=40, required=False)
    gross_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3, label="Gross weight (kg)")
    tare_kg = forms.DecimalField(min_value=Decimal("0"), decimal_places=3, label="Tare weight (kg)")
    location = forms.ModelChoiceField(m.Location.objects.filter(kind__in=["quarantine", "warehouse"]), label="Store in")


class InspectionForm(forms.Form):
    """Fields are built from the lot's active specification."""
    sample_id = forms.CharField(max_length=30, required=False)
    decision = forms.ChoiceField(choices=m.Inspection.DECISIONS)
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 2}), required=False, help_text="Required for hold/reject")

    def __init__(self, spec, *a, **k):
        super().__init__(*a, **k)
        self.spec = spec
        params = {}
        for p in spec.parameters.all():
            rng = []
            if p.min_value is not None:
                rng.append(f"min {p.min_value.normalize():f}")
            if p.max_value is not None:
                rng.append(("below " if p.max_exclusive else "max ") + f"{p.max_value.normalize():f}")
            params[f"p_{p.parameter}"] = forms.DecimalField(label=f"{p.parameter} ({p.unit}; {', '.join(rng)})", decimal_places=3)
        # parameters first
        self.fields = {**params, **self.fields}

    def readings(self):
        return {k[2:]: v for k, v in self.cleaned_data.items() if k.startswith("p_")}


class ProductionOrderForm(forms.ModelForm):
    class Meta:
        model = m.ProductionOrder
        fields = ["recipe", "target_kg"]

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.fields["recipe"].queryset = m.Recipe.objects.filter(status="approved")


class BatchForm(forms.Form):
    order = forms.ModelChoiceField(m.ProductionOrder.objects.filter(status__in=["planned", "running"]))
    output_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3, label="Output (kg)")
    reject_kg = forms.DecimalField(min_value=Decimal("0"), decimal_places=3, initial=0, label="Rejected (kg)")
    location = forms.ModelChoiceField(m.Location.objects.exclude(kind="quarantine"), label="Production / stock location")


class ConsumptionLineForm(forms.Form):
    lot = forms.ModelChoiceField(m.Lot.objects.filter(qc_status="released", origin="receipt"), required=False, label="Source lot (released)")
    qty_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3, required=False, label="Kg to use")


class SalesOrderForm(forms.Form):
    customer = forms.ModelChoiceField(m.Party.objects.filter(kind="customer", active=True))
    customer_po = forms.CharField(max_length=40, required=False)
    item = forms.ModelChoiceField(m.Item.objects.filter(item_type="finished"))
    qty_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3)
    rate_per_kg = forms.DecimalField(min_value=Decimal("0"), decimal_places=2)


class DispatchForm(forms.Form):
    so = forms.ModelChoiceField(m.SalesOrder.objects.filter(status__in=["open", "partial"]), label="Sales order")
    vehicle_reg = forms.CharField(max_length=20, label="Vehicle no.")
    driver = forms.CharField(max_length=80, required=False)
    tare_kg = forms.DecimalField(min_value=Decimal("0"), decimal_places=3, label="Vehicle tare (kg)")
    gross_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3, label="Loaded gross (kg)")
    location = forms.ModelChoiceField(m.Location.objects.filter(kind__in=["fg", "warehouse"]), label="Dispatch from")


class DispatchLineForm(forms.Form):
    lot = forms.ModelChoiceField(m.Lot.objects.filter(qc_status="released", origin="production"), required=False, label="Finished lot (released)")
    bags = forms.IntegerField(min_value=1, required=False)


class RecallForm(forms.Form):
    batch = forms.ModelChoiceField(m.ProductionBatch.objects.exclude(output_lot=None))
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 2}))


class ReceiptForm(forms.Form):
    customer = forms.ModelChoiceField(m.Party.objects.filter(kind="customer", active=True))
    amount = forms.DecimalField(min_value=Decimal("0.01"), decimal_places=2)
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    reference = forms.CharField(max_length=60, label="Reference (cheque / UTR / Tally voucher)")


class ReasonForm(forms.Form):
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 2}))


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = m.Expense
        fields = ["date", "head", "amount", "cost_centre", "note"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}


class StartCountForm(forms.Form):
    location = forms.ModelChoiceField(m.Location.objects.exclude(kind="line"))


class CountLineForm(forms.Form):
    line_id = forms.IntegerField(widget=forms.HiddenInput)
    actual_kg = forms.DecimalField(min_value=Decimal("0"), decimal_places=3, required=False)


class POForm(forms.Form):
    supplier = forms.ModelChoiceField(m.Party.objects.filter(kind="supplier", approved=True, active=True))
    item = forms.ModelChoiceField(m.Item.objects.filter(item_type="raw", active=True), label="Material")
    qty_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3, label="Quantity (kg)")
    rate = forms.DecimalField(min_value=Decimal("0"), decimal_places=2, label="Rate per kg")
    zero_cost = forms.BooleanField(required=False, label="Zero-cost or service collection (Finance approval)")
    terms = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class ClaimForm(forms.Form):
    lot = forms.ModelChoiceField(m.Lot.objects.filter(origin="receipt").order_by("-id"))
    claim_type = forms.ChoiceField(choices=m.SupplierClaim.TYPES)
    qty_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3, label="Affected quantity (kg)")
    amount = forms.DecimalField(min_value=Decimal("0.01"), decimal_places=2, label="Deduction amount")
    note = forms.CharField(max_length=250, required=False)


class BillForm(forms.Form):
    supplier = forms.ModelChoiceField(m.Party.objects.filter(kind="supplier"))
    po = forms.ModelChoiceField(m.PurchaseOrder.objects.exclude(status__in=["draft", "cancelled"]), label="Purchase order")
    bill_no = forms.CharField(max_length=40, label="Supplier bill no.")
    bill_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    amount = forms.DecimalField(min_value=Decimal("0.01"), decimal_places=2, label="Bill amount")


class BillDecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "Approve as an exception"), ("reject", "Reject the bill")])
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 2}))


class BreakdownForm(forms.Form):
    asset = forms.ModelChoiceField(m.Asset.objects.filter(active=True))
    description = forms.CharField(max_length=250, label="What is wrong?")


class CloseMaintenanceForm(forms.Form):
    action_taken = forms.CharField(max_length=250)
    technician = forms.CharField(max_length=80, required=False)
    spares_note = forms.CharField(max_length=200, required=False, label="Spares used")
    cost = forms.DecimalField(min_value=Decimal("0"), decimal_places=2, required=False, initial=0, label="Repair cost")


class QuotationForm(forms.Form):
    customer = forms.ModelChoiceField(m.Party.objects.filter(kind="customer", active=True))
    item = forms.ModelChoiceField(m.Item.objects.filter(item_type="finished"))
    qty_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3)
    rate_per_kg = forms.DecimalField(min_value=Decimal("0.01"), decimal_places=2)
    valid_until = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    note = forms.CharField(max_length=250, required=False)


class ReturnForm(forms.Form):
    dispatch = forms.ModelChoiceField(m.Dispatch.objects.order_by("-id"))
    lot = forms.ModelChoiceField(m.Lot.objects.filter(origin="production").order_by("-id"), label="Finished lot")
    qty_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3, label="Returned quantity (kg)")
    reason = forms.CharField(max_length=250, label="Reason / complaint")


class ReturnDecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=m.SalesReturn.DECISIONS)
    location = forms.ModelChoiceField(m.Location.objects.filter(kind__in=["fg", "warehouse"]), required=False, label="Restock into (if restocking)")
    note = forms.CharField(max_length=250, required=False)


class SupplierReturnForm(forms.Form):
    lot = forms.ModelChoiceField(m.Lot.objects.filter(origin="receipt", qc_status__in=["rejected", "held"]).order_by("-id"))
    qty_kg = forms.DecimalField(min_value=Decimal("0.001"), decimal_places=3)
    mode = forms.ChoiceField(choices=m.SupplierReturn._meta.get_field("mode").choices)
    location = forms.ModelChoiceField(m.Location.objects.exclude(kind="line"), label="Stock location it is removed from")
    note = forms.CharField(max_length=250, required=False)
