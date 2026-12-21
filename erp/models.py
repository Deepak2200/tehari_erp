"""Core data model. Mirrors docs/schema.sql.

Principles
- Lots are the traceability spine: every receipt and every produced batch is a Lot.
- Stock is derived from an append-only StockLedger.
- Only QC-released lots can be issued to production or dispatched (enforced in save()).
"""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction

KG = dict(max_digits=14, decimal_places=3)


# ---------------------------------------------------------------- document numbers
class DocSequence(models.Model):
    prefix = models.CharField(max_length=10, primary_key=True)
    next_no = models.PositiveIntegerField(default=1)


def next_doc_no(prefix):
    with transaction.atomic():
        seq, _ = DocSequence.objects.select_for_update().get_or_create(prefix=prefix)
        n = seq.next_no
        seq.next_no = n + 1
        seq.save(update_fields=["next_no"])
    return f"{prefix}-{n:05d}"


# ---------------------------------------------------------------- masters
class Plant(models.Model):
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=10, choices=[("plant", "Plant"), ("office", "Office")], default="plant")

    def __str__(self):
        return f"{self.code} - {self.name}"


class Location(models.Model):
    KINDS = [("warehouse", "Warehouse"), ("quarantine", "Quarantine"), ("line", "Production line"), ("fg", "Finished goods")]
    plant = models.ForeignKey(Plant, on_delete=models.PROTECT)
    code = models.CharField(max_length=20)
    kind = models.CharField(max_length=12, choices=KINDS, default="warehouse")
    capacity_kg = models.DecimalField(null=True, blank=True, **KG)

    class Meta:
        unique_together = [("plant", "code")]

    def __str__(self):
        return f"{self.plant.code}/{self.code}"


class Item(models.Model):
    TYPES = [("raw", "Raw material"), ("packaging", "Packaging"), ("wip", "Work in progress"),
             ("finished", "Finished goods"), ("scrap", "Scrap"), ("spare", "Spare")]
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=120)
    item_type = models.CharField(max_length=10, choices=TYPES)
    hsn = models.CharField(max_length=10, blank=True)
    gst_rate_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0, help_text="GST % charged on sales of this item; set as advised by the company's accountant")
    list_price_per_kg = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Standard selling price; quotes below the allowed discount need approval")
    bag_kg = models.DecimalField(max_digits=8, decimal_places=3, default=Decimal("40"), help_text="Kg per bag (finished goods)")
    shelf_life_days = models.PositiveIntegerField(null=True, blank=True)
    reorder_level_kg = models.DecimalField(null=True, blank=True, **KG)
    std_cost_per_kg = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Used for batch costing when no PO rate exists")
    tally_item_ref = models.CharField(max_length=100, blank=True)
    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.code} {self.name}"


class Party(models.Model):
    KINDS = [("supplier", "Supplier"), ("customer", "Customer"), ("transporter", "Transporter")]
    kind = models.CharField(max_length=12, choices=KINDS)
    name = models.CharField(max_length=150)
    gstin = models.CharField(max_length=15, blank=True)
    address = models.TextField(blank=True)
    credit_limit = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    state_code = models.CharField(max_length=2, blank=True, help_text="2-digit GST state code, e.g. 27 = Maharashtra. Needed to decide CGST+SGST vs IGST")
    approved = models.BooleanField(default=False, help_text="Suppliers must be approved before any receipt")
    tally_ledger_ref = models.CharField(max_length=150, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        verbose_name_plural = "parties"

    def __str__(self):
        return self.name


class Vehicle(models.Model):
    reg_no = models.CharField(max_length=20, unique=True)
    transporter = models.ForeignKey(Party, null=True, blank=True, on_delete=models.SET_NULL)
    capacity_kg = models.DecimalField(null=True, blank=True, **KG)

    def __str__(self):
        return self.reg_no


# ---------------------------------------------------------------- procurement
class PurchaseOrder(models.Model):
    STATUS = [("draft", "Draft"), ("approved", "Approved"), ("partial", "Partly received"),
              ("closed", "Closed"), ("cancelled", "Cancelled")]
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    supplier = models.ForeignKey(Party, on_delete=models.PROTECT, limit_choices_to={"kind": "supplier"})
    order_date = models.DateField(auto_now_add=True)
    terms = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    zero_cost_approved = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pos_created")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pos_approved")

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("PO")
        super().save(*a, **k)

    def __str__(self):
        return self.doc_no


class PurchaseOrderLine(models.Model):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    qty_kg = models.DecimalField(**KG)
    rate = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    received_kg = models.DecimalField(default=0, **KG)

    def clean(self):
        if self.rate == 0 and not self.po.zero_cost_approved:
            raise ValidationError("Zero-rate lines need the PO to be marked zero-cost approved by finance.")


# ---------------------------------------------------------------- gate and weighbridge
class GatePass(models.Model):
    direction = models.CharField(max_length=3, choices=[("in", "Inbound"), ("out", "Outbound")])
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT)
    driver_name = models.CharField(max_length=80, blank=True)
    party = models.ForeignKey(Party, null=True, blank=True, on_delete=models.SET_NULL)
    ref_doc = models.CharField(max_length=30, blank=True)
    in_time = models.DateTimeField(auto_now_add=True)
    out_time = models.DateTimeField(null=True, blank=True)


class Weighment(models.Model):
    gate_pass = models.ForeignKey(GatePass, on_delete=models.PROTECT)
    slip_no = models.CharField(max_length=20, unique=True, blank=True)
    gross_kg = models.DecimalField(**KG)
    tare_kg = models.DecimalField(**KG)
    source = models.CharField(max_length=6, choices=[("manual", "Manual"), ("device", "Device")], default="manual")
    locked = models.BooleanField(default=True)

    @property
    def net_kg(self):
        return self.gross_kg - self.tare_kg

    def clean(self):
        if self.gross_kg is not None and self.tare_kg is not None and self.gross_kg <= self.tare_kg:
            raise ValidationError("Gross weight must be greater than tare weight.")

    def save(self, *a, **k):
        if self.pk:
            old = Weighment.objects.get(pk=self.pk)
            if old.locked and (old.gross_kg, old.tare_kg) != (self.gross_kg, self.tare_kg):
                raise ValidationError("Weighment is locked; changes need an approved correction.")
        self.clean()
        if not self.slip_no:
            self.slip_no = next_doc_no("WS")
        super().save(*a, **k)


# ---------------------------------------------------------------- lots and stock
class Lot(models.Model):
    QC = [("quarantine", "Quarantine"), ("released", "Released"), ("held", "Held"), ("rejected", "Rejected")]
    lot_no = models.CharField(max_length=20, unique=True, blank=True)
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    origin = models.CharField(max_length=10, choices=[("receipt", "Receipt"), ("production", "Production")])
    supplier = models.ForeignKey(Party, null=True, blank=True, on_delete=models.PROTECT)
    po = models.ForeignKey(PurchaseOrder, null=True, blank=True, on_delete=models.PROTECT)
    weighment = models.ForeignKey(Weighment, null=True, blank=True, on_delete=models.PROTECT)
    supplier_batch = models.CharField(max_length=40, blank=True)
    received_on = models.DateField(auto_now_add=True)
    expiry_date = models.DateField(null=True, blank=True)
    qc_status = models.CharField(max_length=10, choices=QC, default="quarantine")

    def save(self, *a, **k):
        if not self.lot_no:
            self.lot_no = next_doc_no("LOT" if self.origin == "receipt" else "FG")
        super().save(*a, **k)

    @property
    def on_hand_kg(self):
        return self.ledger.aggregate(t=models.Sum("qty_kg"))["t"] or Decimal("0")

    def __str__(self):
        return self.lot_no


class Grn(models.Model):
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    po = models.ForeignKey(PurchaseOrder, null=True, blank=True, on_delete=models.PROTECT)
    weighment = models.ForeignKey(Weighment, on_delete=models.PROTECT)
    lot = models.OneToOneField(Lot, on_delete=models.PROTECT)
    received_kg = models.DecimalField(**KG)
    remarks = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("GRN")
        super().save(*a, **k)


class StockLedger(models.Model):
    TXN = [("receipt", "Receipt"), ("transfer", "Transfer"), ("prod_issue", "Production issue"),
           ("prod_output", "Production output"), ("dispatch", "Dispatch"), ("sales_return", "Sales return"),
           ("adjustment", "Adjustment"), ("disposal", "Disposal")]
    at = models.DateTimeField(auto_now_add=True)
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="ledger")
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    qty_kg = models.DecimalField(**KG)  # +in / -out
    txn_type = models.CharField(max_length=12, choices=TXN)
    src_doc = models.CharField(max_length=30)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    def save(self, *a, **k):
        if self.pk:
            raise ValidationError("Stock ledger is append-only; post a reversing entry instead.")
        super().save(*a, **k)

    def delete(self, *a, **k):
        raise ValidationError("Stock ledger is append-only.")


# ---------------------------------------------------------------- quality
class Spec(models.Model):
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    stage = models.CharField(max_length=10, choices=[("incoming", "Incoming"), ("finished", "Finished")])
    version = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True)

    class Meta:
        unique_together = [("item", "stage", "version")]

    def __str__(self):
        return f"{self.item.code} {self.stage} v{self.version}"


class SpecParameter(models.Model):
    spec = models.ForeignKey(Spec, on_delete=models.CASCADE, related_name="parameters")
    parameter = models.CharField(max_length=30, help_text="e.g. moisture, protein, fat, fibre, sand_silica, aflatoxin")
    unit = models.CharField(max_length=10, default="%")
    min_value = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    max_value = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    max_exclusive = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.spec} {self.parameter}"


class Inspection(models.Model):
    DECISIONS = [("release", "Release"), ("hold", "Hold"), ("reject", "Reject")]
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="inspections")
    spec = models.ForeignKey(Spec, on_delete=models.PROTECT)
    sample_id = models.CharField(max_length=30, blank=True)
    inspector = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    at = models.DateTimeField(auto_now_add=True)
    decision = models.CharField(max_length=8, choices=DECISIONS)
    reason = models.TextField(blank=True)


class InspectionResult(models.Model):
    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="results")
    parameter = models.CharField(max_length=30)
    measured = models.DecimalField(max_digits=10, decimal_places=3)
    unit = models.CharField(max_length=10, default="%")
    passed = models.BooleanField()


# ---------------------------------------------------------------- production
class Recipe(models.Model):
    product = models.ForeignKey(Item, on_delete=models.PROTECT, limit_choices_to={"item_type": "finished"})
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=10, choices=[("draft", "Draft"), ("approved", "Approved"), ("retired", "Retired")], default="draft")
    expected_loss_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("4"))
    loss_tolerance_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("3"))
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        unique_together = [("product", "version")]

    def approve(self, user):
        total = sum(l.pct for l in self.lines.all())
        if total != Decimal("100"):
            raise ValidationError(f"Recipe lines must total 100% (currently {total}%).")
        self.status, self.approved_by = "approved", user
        self.save()

    def __str__(self):
        return f"{self.product.name} v{self.version}"


class RecipeLine(models.Model):
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, limit_choices_to={"item_type": "raw"})
    pct = models.DecimalField(max_digits=6, decimal_places=3)


class ProductionOrder(models.Model):
    STATUS = [("planned", "Planned"), ("running", "Running"), ("closed", "Closed"), ("cancelled", "Cancelled")]
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    recipe = models.ForeignKey(Recipe, on_delete=models.PROTECT)
    target_kg = models.DecimalField(**KG)
    status = models.CharField(max_length=10, choices=STATUS, default="planned")
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("PRD")
        super().save(*a, **k)

    def __str__(self):
        return self.doc_no


class ProductionBatch(models.Model):
    batch_no = models.CharField(max_length=20, unique=True, blank=True)
    order = models.ForeignKey(ProductionOrder, on_delete=models.PROTECT, related_name="batches")
    output_lot = models.OneToOneField(Lot, null=True, blank=True, on_delete=models.PROTECT)
    input_kg = models.DecimalField(default=0, **KG)
    output_kg = models.DecimalField(default=0, **KG)
    reject_kg = models.DecimalField(default=0, **KG)
    process_loss_kg = models.DecimalField(default=0, **KG)
    bags = models.PositiveIntegerField(default=0)
    loose_kg = models.DecimalField(default=0, **KG)
    variance_flag = models.BooleanField(default=False)
    variance_note = models.CharField(max_length=200, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    @property
    def yield_pct(self):
        return (self.output_kg / self.input_kg * 100).quantize(Decimal("0.1")) if self.input_kg else Decimal("0")

    def save(self, *a, **k):
        if not self.batch_no:
            self.batch_no = next_doc_no("BAT")
        super().save(*a, **k)

    def __str__(self):
        return self.batch_no


class BatchConsumption(models.Model):
    """Genealogy: which source lots (and how much) went into which batch."""
    batch = models.ForeignKey(ProductionBatch, on_delete=models.CASCADE, related_name="consumption")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="consumed_in")
    qty_kg = models.DecimalField(**KG)
    approved_deviation = models.BooleanField(default=False)

    def save(self, *a, **k):
        if self.lot.qc_status != "released" and not self.approved_deviation:
            raise ValidationError(f"Lot {self.lot.lot_no} is not QC-released.")
        super().save(*a, **k)


# ---------------------------------------------------------------- sales and dispatch
class SalesOrder(models.Model):
    STATUS = [("credit_hold", "Credit hold"), ("open", "Open"), ("partial", "Partly dispatched"), ("closed", "Closed"), ("cancelled", "Cancelled")]
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    customer = models.ForeignKey(Party, on_delete=models.PROTECT, limit_choices_to={"kind": "customer"})
    customer_po = models.CharField(max_length=40, blank=True)
    hold_note = models.CharField(max_length=250, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="open")
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("SO")
        super().save(*a, **k)

    def __str__(self):
        return f"{self.doc_no} ({self.customer})"


class SalesOrderLine(models.Model):
    so = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, limit_choices_to={"item_type": "finished"})
    qty_kg = models.DecimalField(**KG)
    rate_per_kg = models.DecimalField(max_digits=10, decimal_places=2)
    dispatched_kg = models.DecimalField(default=0, **KG)


class Dispatch(models.Model):
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    so = models.ForeignKey(SalesOrder, on_delete=models.PROTECT, related_name="dispatches")
    gate_pass = models.ForeignKey(GatePass, null=True, on_delete=models.PROTECT)
    weighment = models.ForeignKey(Weighment, null=True, on_delete=models.PROTECT)
    invoice_no = models.CharField(max_length=20, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=0, help_text="Invoice total including GST")
    taxable_value = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    status = models.CharField(max_length=10, default="confirmed")
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("DC")
        super().save(*a, **k)

    def __str__(self):
        return self.doc_no


class DispatchLine(models.Model):
    dispatch = models.ForeignKey(Dispatch, on_delete=models.CASCADE, related_name="lines")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="dispatched_in")
    bags = models.PositiveIntegerField()
    qty_kg = models.DecimalField(**KG)

    def save(self, *a, **k):
        if self.lot.qc_status != "released":
            raise ValidationError(f"Lot {self.lot.lot_no} is not QC-released.")
        super().save(*a, **k)


# ---------------------------------------------------------------- finance / integration / audit
class TallyOutbox(models.Model):
    STATUS = [("pending", "Pending"), ("posted", "Posted"), ("failed", "Failed")]
    erp_doc_type = models.CharField(max_length=20)
    erp_doc_id = models.BigIntegerField()
    voucher_type = models.CharField(max_length=20)
    payload = models.JSONField()
    status = models.CharField(max_length=8, choices=STATUS, default="pending")
    tally_ref = models.CharField(max_length=60, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveIntegerField(default=0)
    queued_at = models.DateTimeField(auto_now_add=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [("erp_doc_type", "erp_doc_id", "voucher_type")]  # duplicate prevention


class AuditLog(models.Model):
    at = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    entity = models.CharField(max_length=40)
    entity_id = models.BigIntegerField()
    action = models.CharField(max_length=10)
    detail = models.JSONField(default=dict)

    class Meta:
        ordering = ["-at"]

    def save(self, *a, **k):
        if self.pk:
            raise ValidationError("Audit log is append-only.")
        super().save(*a, **k)


# ---------------------------------------------------------------- credit, costing, expenses, stock counts
class Receipt(models.Model):
    """Customer payment received (entered manually or pulled from Tally)."""
    customer = models.ForeignKey(Party, on_delete=models.PROTECT, limit_choices_to={"kind": "customer"})
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    date = models.DateField()
    reference = models.CharField(max_length=60)
    source = models.CharField(max_length=6, choices=[("manual", "Manual"), ("tally", "Tally")], default="manual")

    class Meta:
        unique_together = [("customer", "reference")]  # a receipt can be imported only once


class CostSetting(models.Model):
    """Single row of costing parameters used for provisional batch cost."""
    conversion_cost_per_kg = models.DecimalField(max_digits=8, decimal_places=2, default=0, help_text="Power + labour + allocated overhead per kg of output")
    bag_cost = models.DecimalField(max_digits=8, decimal_places=2, default=0, help_text="Packaging cost per finished bag")
    max_discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=5, help_text="Quotes below list price by more than this % need approval")
    company_gstin = models.CharField(max_length=15, blank=True)
    company_state_code = models.CharField(max_length=2, default="27", help_text="Seller's GST state code (27 = Maharashtra)")
    company_name = models.CharField(max_length=120, default="Taheri Enterprises")
    company_address = models.CharField(max_length=250, blank=True)

    @classmethod
    def get(cls):
        return cls.objects.first() or cls.objects.create()


class Expense(models.Model):
    HEADS = [("freight", "Freight"), ("power", "Power"), ("labour", "Labour"), ("maintenance", "Maintenance"),
             ("packaging", "Packaging"), ("other", "Other")]
    date = models.DateField()
    head = models.CharField(max_length=12, choices=HEADS)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    cost_centre = models.CharField(max_length=40, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)


class StockCount(models.Model):
    STATUS = [("open", "Counting"), ("submitted", "Submitted"), ("approved", "Approved")]
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    status = models.CharField(max_length=10, choices=STATUS, default="open")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="counts_started")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="counts_approved")
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("CNT")
        super().save(*a, **k)


class StockCountLine(models.Model):
    count = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name="lines")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    book_kg = models.DecimalField(**KG)  # frozen when the count starts
    actual_kg = models.DecimalField(null=True, blank=True, **KG)

    @property
    def variance_kg(self):
        return None if self.actual_kg is None else self.actual_kg - self.book_kg


# ---------------------------------------------------------------- supplier claims and bill matching
class SupplierClaim(models.Model):
    TYPES = [("short", "Short delivery"), ("contamination", "Contamination"), ("quality", "Quality below spec"), ("other", "Other")]
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="claims")
    claim_type = models.CharField(max_length=14, choices=TYPES)
    qty_kg = models.DecimalField(**KG)
    amount = models.DecimalField(max_digits=14, decimal_places=2, help_text="Deduction to recover from the supplier")
    note = models.CharField(max_length=250, blank=True)
    status = models.CharField(max_length=10, choices=[("open", "Open"), ("settled", "Settled"), ("cancelled", "Cancelled")], default="open")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created = models.DateTimeField(auto_now_add=True)


class PurchaseBill(models.Model):
    STATUS = [("matched", "Matched"), ("mismatch", "Mismatch: needs approval"), ("approved", "Approved with exception"), ("rejected", "Rejected")]
    supplier = models.ForeignKey(Party, on_delete=models.PROTECT, limit_choices_to={"kind": "supplier"})
    bill_no = models.CharField(max_length=40)
    bill_date = models.DateField()
    po = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    expected_amount = models.DecimalField(max_digits=14, decimal_places=2)
    status = models.CharField(max_length=10, choices=STATUS)
    note = models.CharField(max_length=250, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="bills_created")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="bills_decided")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("supplier", "bill_no")]  # the same supplier bill cannot be entered twice


# ---------------------------------------------------------------- plant maintenance
class Asset(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=100)
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.SET_NULL)
    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.code} {self.name}"


class MaintenanceOrder(models.Model):
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name="orders")
    kind = models.CharField(max_length=10, choices=[("breakdown", "Breakdown"), ("preventive", "Preventive")])
    description = models.CharField(max_length=250)
    opened_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)
    action_taken = models.CharField(max_length=250, blank=True)
    technician = models.CharField(max_length=80, blank=True)
    spares_note = models.CharField(max_length=200, blank=True)
    cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("MNT")
        super().save(*a, **k)

    @property
    def is_open(self):
        return self.closed_at is None

    @property
    def downtime_hours(self):
        if self.kind != "breakdown" or not self.closed_at:
            return Decimal("0")
        return (Decimal((self.closed_at - self.opened_at).total_seconds()) / 3600).quantize(Decimal("0.01"))


class PMSchedule(models.Model):
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="pm_schedules")
    task = models.CharField(max_length=150)
    every_days = models.PositiveIntegerField()
    last_done = models.DateField(null=True, blank=True)
    start_date = models.DateField(help_text="First due date if never done")

    @property
    def next_due(self):
        from datetime import timedelta
        return self.start_date if not self.last_done else self.last_done + timedelta(days=self.every_days)


# ---------------------------------------------------------------- quotations, customer returns, supplier returns
class Quotation(models.Model):
    STATUS = [("needs_approval", "Needs approval"), ("approved", "Approved"), ("rejected", "Rejected"), ("converted", "Converted to order")]
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    customer = models.ForeignKey(Party, on_delete=models.PROTECT, limit_choices_to={"kind": "customer"})
    item = models.ForeignKey(Item, on_delete=models.PROTECT, limit_choices_to={"item_type": "finished"})
    qty_kg = models.DecimalField(**KG)
    rate_per_kg = models.DecimalField(max_digits=10, decimal_places=2)
    valid_until = models.DateField()
    status = models.CharField(max_length=14, choices=STATUS)
    note = models.CharField(max_length=250, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="quotes_created")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="quotes_approved")
    so = models.ForeignKey(SalesOrder, null=True, blank=True, on_delete=models.SET_NULL)
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("QT")
        super().save(*a, **k)


class SalesReturn(models.Model):
    DECISIONS = [("restock", "Fit for sale: restock"), ("dispose", "Not fit: dispose"), ("replace", "Replace goods (no credit)")]
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    dispatch = models.ForeignKey(Dispatch, on_delete=models.PROTECT, related_name="returns")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    qty_kg = models.DecimalField(**KG)
    reason = models.CharField(max_length=250)
    status = models.CharField(max_length=10, choices=[("registered", "Awaiting QC"), ("decided", "QC decided"), ("credited", "Credit note issued"), ("closed", "Closed")], default="registered")
    decision = models.CharField(max_length=10, choices=DECISIONS, blank=True)
    decision_note = models.CharField(max_length=250, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="returns_created")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="returns_decided")
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("RET")
        super().save(*a, **k)


class CreditNote(models.Model):
    doc_no = models.CharField(max_length=20, unique=True, blank=True)
    customer = models.ForeignKey(Party, on_delete=models.PROTECT)
    sales_return = models.OneToOneField(SalesReturn, on_delete=models.PROTECT)
    taxable_value = models.DecimalField(max_digits=14, decimal_places=2)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **k):
        if not self.doc_no:
            self.doc_no = next_doc_no("CN")
        super().save(*a, **k)


class SupplierReturn(models.Model):
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="supplier_returns")
    qty_kg = models.DecimalField(**KG)
    mode = models.CharField(max_length=10, choices=[("return", "Returned to supplier"), ("disposal", "Safely disposed")])
    note = models.CharField(max_length=250, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created = models.DateTimeField(auto_now_add=True)
