from decimal import Decimal as D

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse

from erp import models as m
from erp import services as svc

GOOD_RM = {"moisture": "11.5", "sand_silica": "1.2", "aflatoxin": "12"}
GOOD_RN = {"fat": "8.4", "protein": "10.2", "fibre": "10", "moisture": "10.8", "sand_silica": "1.5", "aflatoxin": "9"}


class FlowBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", password="Test-pass-123", verbosity=0)
        cls.user = User.objects.get(username="management")
        cls.sup = m.Party.objects.get(name="Parle Products")
        cls.cust = m.Party.objects.get(name="Hindustan Feeds")
        cls.bis = m.Item.objects.get(code="RM-BIS")
        cls.quar = m.Location.objects.get(code="QUAR")
        cls.fgw = m.Location.objects.get(code="FGW")
        cls.line = m.Location.objects.get(code="LINE1")

    def receive(self, gross=18500, tare=6200, **kw):
        return svc.receive_material(self.user, supplier=self.sup, item=self.bis, vehicle_reg="mh42ab1204", driver="R",
                                    gross_kg=gross, tare_kg=tare, location=self.quar, **kw)

    def released_lot(self, **kw):
        lot = self.receive(**kw).lot
        svc.record_inspection(self.user, lot, GOOD_RM, "release")
        lot.refresh_from_db()
        return lot

    def make_batch(self, lot, qty=10000, out=9600, rej=0):
        recipe = m.Recipe.objects.get(product__code="FG-RN")
        order = m.ProductionOrder.objects.create(recipe=recipe, target_kg=D(10000))
        return svc.create_batch(self.user, order, [(lot, qty)], output_kg=out, reject_kg=rej, location=self.line)


class InboundTests(FlowBase):
    def test_receipt_creates_quarantine_lot_and_stock(self):
        grn = self.receive()
        self.assertEqual(grn.received_kg, D("12300"))
        self.assertEqual(grn.lot.qc_status, "quarantine")
        self.assertEqual(svc.stock_on_hand(grn.lot), D("12300"))

    def test_unapproved_supplier_blocked(self):
        self.sup.approved = False
        self.sup.save()
        with self.assertRaises(ValidationError):
            self.receive()

    def test_tare_not_below_gross(self):
        with self.assertRaises(ValidationError):
            self.receive(gross=5000, tare=6000)

    def test_weighment_locked(self):
        w = self.receive().weighment
        w.gross_kg = D("99999")
        with self.assertRaises(ValidationError):
            w.save()

    def test_po_must_be_approved(self):
        po = m.PurchaseOrder.objects.create(supplier=self.sup)
        with self.assertRaises(ValidationError):
            self.receive(po=po)


class QualityTests(FlowBase):
    def test_failing_lot_cannot_be_released(self):
        lot = self.receive().lot
        bad = {**GOOD_RM, "aflatoxin": "20"}  # limit is strictly below 20
        with self.assertRaises(ValidationError):
            svc.record_inspection(self.user, lot, bad, "release")
        lot.refresh_from_db()
        self.assertEqual(lot.qc_status, "quarantine")

    def test_reject_needs_reason(self):
        lot = self.receive().lot
        with self.assertRaises(ValidationError):
            svc.record_inspection(self.user, lot, {**GOOD_RM, "moisture": "20"}, "reject")
        svc.record_inspection(self.user, lot, {**GOOD_RM, "moisture": "20"}, "reject", reason="wet")
        lot.refresh_from_db()
        self.assertEqual(lot.qc_status, "rejected")

    def test_release_passes_when_in_spec(self):
        self.assertEqual(self.released_lot().qc_status, "released")


class ProductionTests(FlowBase):
    def test_quarantined_lot_cannot_be_issued(self):
        lot = self.receive().lot
        order = m.ProductionOrder.objects.create(recipe=m.Recipe.objects.get(product__code="FG-RN"), target_kg=D(100))
        with self.assertRaises(ValidationError):
            svc.create_batch(self.user, order, [(lot, 1000)], output_kg=900, reject_kg=0, location=self.line)
        self.assertEqual(svc.stock_on_hand(lot), D("12300"))  # rolled back

    def test_batch_genealogy_and_stock(self):
        lot = self.released_lot()
        b = self.make_batch(lot)
        self.assertEqual(svc.stock_on_hand(lot), D("2300"))
        self.assertEqual(b.bags, 240)
        self.assertEqual(b.output_lot.qc_status, "quarantine")
        self.assertEqual(svc.trace_back(b), [(lot, D("10000"))])

    def test_cannot_issue_more_than_stock(self):
        lot = self.released_lot()
        with self.assertRaises(ValidationError):
            self.make_batch(lot, qty=50000, out=100)

    def test_variance_flag(self):
        lot = self.released_lot()
        b = self.make_batch(lot, qty=10000, out=8000)  # 20% loss vs 4% expected
        self.assertTrue(b.variance_flag)

    def test_ledger_append_only(self):
        entry = self.receive().lot.ledger.first()
        entry.qty_kg = 1
        with self.assertRaises(ValidationError):
            entry.save()
        with self.assertRaises(ValidationError):
            entry.delete()


class SalesTests(FlowBase):
    def setUp(self):
        lot = self.released_lot()
        self.batch = self.make_batch(lot)
        self.fg = self.batch.output_lot
        rn = m.Item.objects.get(code="FG-RN")
        self.so = m.SalesOrder.objects.create(customer=self.cust)
        m.SalesOrderLine.objects.create(so=self.so, item=rn, qty_kg=D("4000"), rate_per_kg=D("25"))

    def release_fg(self):
        svc.record_inspection(self.user, self.fg, GOOD_RN, "release")

    def send(self, bags=100, tare=7000, gross=11000):
        self.fg.refresh_from_db()
        return svc.dispatch_goods(self.user, self.so, [(self.fg, bags)], vehicle_reg="MH12XX1", driver="A", tare_kg=tare, gross_kg=gross, location=self.fgw)

    def test_cannot_dispatch_unreleased_fg(self):
        with self.assertRaises(ValidationError):
            self.send()

    def test_fg_below_spec_cannot_release(self):
        with self.assertRaises(ValidationError):
            svc.record_inspection(self.user, self.fg, {**GOOD_RN, "fat": "7"}, "release")

    def test_dispatch_flow_and_tally_queue(self):
        self.release_fg()
        dc = self.send()
        self.assertEqual(svc.stock_on_hand(self.fg), D("5600"))
        self.so.refresh_from_db()
        self.assertEqual(self.so.status, "closed")
        ob = m.TallyOutbox.objects.get(erp_doc_id=dc.pk)
        self.assertEqual(ob.payload["amount"], "100000.00")
        self.assertEqual(ob.status, "pending")

    def test_weight_mismatch_rolls_back(self):
        self.release_fg()
        before = svc.stock_on_hand(self.fg)
        with self.assertRaises(ValidationError):
            self.send(gross=10500)
        self.assertEqual(svc.stock_on_hand(self.fg), before)
        self.assertEqual(m.Dispatch.objects.count(), 0)

    def test_cannot_exceed_order(self):
        self.release_fg()
        with self.assertRaises(ValidationError):
            self.send(bags=101, gross=11040)

    def test_trace_forward_and_recall(self):
        self.release_fg()
        self.send()
        src = svc.trace_back(self.batch)[0][0]
        fwd = svc.trace_forward(src)
        self.assertEqual(fwd[0][1][0].dispatch.so.customer, self.cust)
        affected = svc.recall_batch(self.user, self.batch, "contamination suspected")
        self.assertEqual(len(affected), 1)
        self.fg.refresh_from_db()
        self.assertEqual(self.fg.qc_status, "held")


class WebTests(FlowBase):
    def test_pages_render_for_management(self):
        self.client.login(username="management", password="Test-pass-123")
        for name in ["dashboard", "receive", "lots", "qc_queue", "production", "batch_new", "batches", "sales",
                     "dispatch_new", "dispatches", "trace", "recall", "stock", "tally", "audit"]:
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)

    def test_role_restriction(self):
        self.client.login(username="sales", password="Test-pass-123")
        self.assertEqual(self.client.get("/qc/").status_code, 403)
        self.assertEqual(self.client.get("/sales/").status_code, 200)

    def test_login_required(self):
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_receive_via_form(self):
        self.client.login(username="stores", password="Test-pass-123")
        r = self.client.post("/receive/", {"supplier": self.sup.pk, "item": self.bis.pk, "vehicle_reg": "MH1", "driver": "x",
                                           "gross_kg": "9000", "tare_kg": "3000", "location": self.quar.pk}, follow=True)
        self.assertContains(r, "quarantine")
        self.assertEqual(m.Lot.objects.count(), 1)

    def test_audit_written(self):
        self.receive()
        self.assertTrue(m.AuditLog.objects.filter(entity="Lot", action="create").exists())

    def test_agent_api_token(self):
        from django.test import override_settings
        self.assertEqual(self.client.get("/api/tally/pending/").status_code, 401)
        with override_settings(TALLY_AGENT_TOKEN="s3cret"):
            r = self.client.get("/api/tally/pending/", headers={"Authorization": "Bearer s3cret"})
            self.assertEqual(r.status_code, 200)


class FormFlowTests(FlowBase):
    """Whole workflow through the HTML forms, as plant users would do it."""

    def login(self, who):
        self.client.login(username=who, password="Test-pass-123")

    def test_end_to_end_via_web(self):
        self.login("stores")
        self.client.post("/receive/", {"supplier": self.sup.pk, "item": self.bis.pk, "vehicle_reg": "MH1", "gross_kg": "18500", "tare_kg": "6200", "location": self.quar.pk})
        lot = m.Lot.objects.get()
        self.login("qc")
        r = self.client.post(f"/qc/{lot.pk}/", {"p_moisture": "11", "p_sand_silica": "1", "p_aflatoxin": "5", "decision": "release"}, follow=True)
        lot.refresh_from_db()
        self.assertEqual(lot.qc_status, "released", r.content.decode()[:500])

        self.login("production")
        order = m.ProductionOrder.objects.create(recipe=m.Recipe.objects.get(product__code="FG-RN"), target_kg=D(10000))
        data = {"order": order.pk, "output_kg": "9600", "reject_kg": "0", "location": self.line.pk,
                "form-TOTAL_FORMS": "4", "form-INITIAL_FORMS": "0", "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "1000",
                "form-0-lot": lot.pk, "form-0-qty_kg": "10000"}
        self.client.post("/batches/new/", data)
        batch = m.ProductionBatch.objects.get()
        fg = batch.output_lot
        self.client.get(f"/batches/{batch.pk}/")

        self.login("qc")
        self.client.post(f"/qc/{fg.pk}/", {"p_fat": "8.4", "p_protein": "10.2", "p_fibre": "10", "p_moisture": "10.5", "p_sand_silica": "1", "p_aflatoxin": "3", "decision": "release"})
        fg.refresh_from_db()
        self.assertEqual(fg.qc_status, "released")

        self.login("sales")
        self.client.post("/sales/", {"customer": self.cust.pk, "item": m.Item.objects.get(code="FG-RN").pk, "qty_kg": "4000", "rate_per_kg": "25"})
        so = m.SalesOrder.objects.get()

        self.login("dispatch")
        data = {"so": so.pk, "vehicle_reg": "MH12", "tare_kg": "7000", "gross_kg": "11000", "location": self.fgw.pk,
                "form-TOTAL_FORMS": "3", "form-INITIAL_FORMS": "0", "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "1000",
                "form-0-lot": fg.pk, "form-0-bags": "100"}
        self.client.post("/dispatch/new/", data)
        self.assertEqual(m.Dispatch.objects.count(), 1)

        self.login("qc")
        r = self.client.get(f"/trace/?code={batch.batch_no}")
        self.assertContains(r, "Hindustan Feeds")
        self.assertContains(r, "Parle Products")
        r = self.client.get(f"/trace/?code={lot.lot_no}")
        self.assertContains(r, "Hindustan Feeds")

        self.login("finance")
        r = self.client.get("/tally/")
        self.assertContains(r, "pending")


class CreditTests(FlowBase):
    def setUp(self):
        self.rn = m.Item.objects.get(code="FG-RN")
        self.cust.credit_limit = D("50000")
        self.cust.save()

    def order(self, qty, rate=25):
        return svc.create_sales_order(self.user, self.cust, self.rn, qty, rate)

    def test_within_limit_is_open(self):
        self.assertEqual(self.order(1000).status, "open")  # 25,000

    def test_over_limit_goes_on_hold_and_cannot_dispatch(self):
        so = self.order(4000)  # 100,000 > 50,000
        self.assertEqual(so.status, "credit_hold")
        with self.assertRaises(ValidationError):
            svc.dispatch_goods(self.user, so, [], vehicle_reg="X", driver="", tare_kg=1, gross_kg=2, location=self.fgw)

    def test_open_orders_count_toward_exposure(self):
        self.assertEqual(self.order(1500).status, "open")   # 37,500
        self.assertEqual(self.order(1000).status, "credit_hold")  # +25,000 > 50,000

    def test_release_needs_reason(self):
        so = self.order(4000)
        with self.assertRaises(ValidationError):
            svc.release_credit_hold(self.user, so, " ")
        svc.release_credit_hold(self.user, so, "Approved by director")
        so.refresh_from_db()
        self.assertEqual(so.status, "open")

    def test_receipts_reduce_outstanding_and_are_idempotent(self):
        lot = self.released_lot()
        batch = self.make_batch(lot)
        svc.record_inspection(self.user, batch.output_lot, GOOD_RN, "release")
        so = self.order(4000, rate=10)  # 40,000 fits the limit
        svc.release_credit_hold(self.user, so, "x") if so.status == "credit_hold" else None
        svc.dispatch_goods(self.user, so, [(batch.output_lot, 100)], vehicle_reg="V1", driver="", tare_kg=7000, gross_kg=11000, location=self.fgw)
        self.assertEqual(svc.customer_outstanding(self.cust), D("40000.00"))
        svc.record_receipt(self.cust, 15000, "2026-12-01", "UTR1")
        self.assertEqual(svc.customer_outstanding(self.cust), D("25000.00"))
        with self.assertRaises(ValidationError):
            svc.record_receipt(self.cust, 15000, "2026-12-01", "UTR1")


class CostingTests(FlowBase):
    def test_batch_cost_components(self):
        lot = self.released_lot()
        b = self.make_batch(lot, qty=10000, out=9600)      # 240 bags
        c = svc.batch_cost(b)
        # material 10000 kg x 2.00 std; bags 240 x 6; conversion 9600 x 3.50
        self.assertEqual(c["material"], D("20000.00"))
        self.assertEqual(c["packaging"], D("1440.00"))
        self.assertEqual(c["conversion"], D("33600.00"))
        self.assertEqual(c["total"], D("55040.00"))
        self.assertEqual(c["per_kg"], D("5.73"))

    def test_po_rate_overrides_standard_cost(self):
        po = m.PurchaseOrder.objects.create(supplier=self.sup, status="approved")
        m.PurchaseOrderLine.objects.create(po=po, item=self.bis, qty_kg=D("20000"), rate=D("5"))
        lot = self.released_lot(po=po)
        b = self.make_batch(lot, qty=10000, out=9600)
        self.assertEqual(svc.batch_cost(b)["material"], D("50000.00"))


class StockCountTests(FlowBase):
    def setUp(self):
        self.lot = self.released_lot()
        self.counter = User.objects.get(username="stores")
        self.approver = User.objects.get(username="management")

    def test_count_variance_posts_adjustment_after_second_person_approves(self):
        count = svc.start_count(self.counter, self.quar)
        line = count.lines.get()
        self.assertEqual(line.book_kg, D("12300"))
        svc.submit_count(count, {line.pk: D("12250")})
        with self.assertRaises(ValidationError):                 # starter cannot approve
            svc.approve_count(self.counter, count)
        svc.approve_count(self.approver, count)
        self.assertEqual(svc.stock_on_hand(self.lot), D("12250"))
        self.assertEqual(self.lot.ledger.filter(txn_type="adjustment").count(), 1)

    def test_must_count_every_line_and_no_double_count(self):
        count = svc.start_count(self.counter, self.quar)
        with self.assertRaises(ValidationError):
            svc.submit_count(count, {})
        with self.assertRaises(ValidationError):
            svc.start_count(self.counter, self.quar)

    def test_unsubmitted_count_cannot_be_approved(self):
        count = svc.start_count(self.counter, self.quar)
        with self.assertRaises(ValidationError):
            svc.approve_count(self.approver, count)


class NewPagesTests(FlowBase):
    def test_pages_and_receipt_import_api(self):
        self.client.login(username="finance", password="Test-pass-123")
        for name in ["credit", "receipts", "costing", "expenses"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.client.post("/expenses/", {"date": "2026-12-01", "head": "freight", "amount": "1500", "cost_centre": "BRM"})
        self.assertEqual(m.Expense.objects.count(), 1)
        self.client.login(username="stores", password="Test-pass-123")
        self.assertEqual(self.client.get(reverse("counts")).status_code, 200)
        self.assertEqual(self.client.get(reverse("expenses")).status_code, 403)

        from django.test import override_settings
        body = '[{"customer": "Hindustan Feeds", "amount": "5000", "date": "2026-12-02", "reference": "TV-1"}, {"customer": "Nobody", "amount": "1", "date": "2026-12-02", "reference": "TV-2"}]'
        with override_settings(TALLY_AGENT_TOKEN="tok"):
            h = {"Authorization": "Bearer tok"}
            r = self.client.post("/api/tally/receipts/", body, content_type="application/json", headers=h)
            self.assertEqual(r.json(), {"imported": 1, "skipped": 0, "unknown_customers": ["Nobody"]})
            r = self.client.post("/api/tally/receipts/", body, content_type="application/json", headers=h)
            self.assertEqual(r.json()["imported"], 0)  # same reference is not imported twice
        self.assertEqual(m.Receipt.objects.count(), 1)

    def test_count_workflow_through_forms(self):
        lot = self.released_lot()
        self.client.login(username="stores", password="Test-pass-123")
        self.client.post("/counts/", {"location": self.quar.pk})
        count = m.StockCount.objects.get()
        line = count.lines.get()
        r = self.client.post(f"/counts/{count.pk}/", {"form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "1", "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "1000",
                                                       "form-0-line_id": line.pk, "form-0-actual_kg": "12000"}, follow=True)
        count.refresh_from_db()
        self.assertEqual(count.status, "submitted")
        self.client.login(username="management", password="Test-pass-123")
        self.client.post(f"/counts/{count.pk}/")
        count.refresh_from_db()
        self.assertEqual(count.status, "approved")
        self.assertEqual(svc.stock_on_hand(lot), D("12000"))


class BootstrapTests(TestCase):
    def test_setup_is_idempotent_and_creates_admin_and_masters(self):
        import os
        from unittest import mock
        from erp import bootstrap
        env = {"DJANGO_SUPERUSER_USERNAME": "owner", "DJANGO_SUPERUSER_PASSWORD": "Strong-pass-1"}
        with mock.patch.dict(os.environ, env):
            bootstrap.setup()
            bootstrap.setup()  # second run must change nothing
        self.assertEqual(User.objects.filter(is_superuser=True).count(), 1)
        self.assertTrue(m.Item.objects.filter(code="FG-RN").exists())
        self.assertEqual(m.Recipe.objects.count(), 2)
        self.assertFalse(User.objects.filter(username="qc").exists())  # no demo users without SEED_DEMO_PASSWORD


class ProcurementTests(FlowBase):
    def setUp(self):
        self.buyer = User.objects.get(username="purchase")
        self.po = svc.create_po(self.buyer, self.sup, self.bis, 20000, 5, "net 30")

    def received_po(self, gross=18500, tare=6200):
        svc.approve_po(self.user, self.po)
        lot = self.receive(po=self.po).lot
        svc.record_inspection(self.user, lot, GOOD_RM, "release")
        return lot

    def test_po_four_eyes_and_receipt_gate(self):
        with self.assertRaises(ValidationError):
            svc.approve_po(self.buyer, self.po)           # creator cannot approve
        with self.assertRaises(ValidationError):
            self.receive(po=self.po)                      # draft PO cannot be received against
        svc.approve_po(self.user, self.po)
        self.assertEqual(self.receive(po=self.po).lot.po, self.po)

    def test_zero_rate_needs_zero_cost_flag(self):
        with self.assertRaises(ValidationError):
            svc.create_po(self.buyer, self.sup, self.bis, 1000, 0)
        self.assertTrue(svc.create_po(self.buyer, self.sup, self.bis, 1000, 0, zero_cost=True).zero_cost_approved)

    def test_payable_counts_only_released_lots_less_claims(self):
        lot = self.received_po()                                       # 12,300 kg x 5
        self.assertEqual(svc.po_expected_amount(self.po), D("61500.00"))
        bad = self.receive(po=self.po).lot                             # stays quarantined: not payable
        self.assertEqual(svc.po_expected_amount(self.po), D("61500.00"))
        svc.raise_claim(self.user, lot, "contamination", 300, 1500, "stones")
        self.assertEqual(svc.po_expected_amount(self.po), D("60000.00"))

    def test_bill_matching_flow(self):
        lot = self.received_po()
        svc.raise_claim(self.user, lot, "short", 300, 1500)
        ok = svc.verify_bill(self.buyer, self.sup, "B-1", "2026-12-05", self.po, "60000")
        self.assertEqual(ok.status, "matched")
        self.assertTrue(m.TallyOutbox.objects.filter(voucher_type="Purchase", erp_doc_id=ok.pk).exists())
        with self.assertRaises(ValidationError):                       # duplicate supplier bill
            svc.verify_bill(self.buyer, self.sup, "B-1", "2026-12-05", self.po, "60000")
        bad = svc.verify_bill(self.buyer, self.sup, "B-2", "2026-12-05", self.po, "65000")
        self.assertEqual(bad.status, "mismatch")
        self.assertFalse(m.TallyOutbox.objects.filter(erp_doc_id=bad.pk, voucher_type="Purchase").exists())
        with self.assertRaises(ValidationError):
            svc.decide_bill(self.buyer, bad, True, "ok")               # entered it, cannot decide it
        with self.assertRaises(ValidationError):
            svc.decide_bill(self.user, bad, True, "")                  # reason required
        svc.decide_bill(self.user, bad, True, "Freight agreed by phone")
        self.assertTrue(m.TallyOutbox.objects.filter(erp_doc_id=bad.pk, voucher_type="Purchase").exists())

    def test_bill_for_unreceived_po_is_a_mismatch(self):
        svc.approve_po(self.user, self.po)
        self.assertEqual(svc.verify_bill(self.buyer, self.sup, "B-9", "2026-12-05", self.po, "100").status, "mismatch")

    def test_claim_cannot_exceed_received_quantity(self):
        lot = self.receive().lot
        with self.assertRaises(ValidationError):
            svc.raise_claim(self.user, lot, "short", 99999, 10)


class ReportTests(FlowBase):
    def test_reports_render_csv_and_sustainability_math(self):
        lot = self.released_lot()
        rejected = self.receive().lot
        svc.record_inspection(self.user, rejected, {**GOOD_RM, "moisture": "25"}, "reject", reason="wet")
        self.make_batch(lot, qty=10000, out=9600, rej=100)
        self.client.login(username="management", password="Test-pass-123")
        self.assertEqual(self.client.get("/reports/").status_code, 200)
        for slug in ["supplier-quality", "yield", "sales-customer", "stock-ageing", "sustainability"]:
            self.assertEqual(self.client.get(f"/reports/{slug}/").status_code, 200, slug)
            r = self.client.get(f"/reports/{slug}/?format=csv")
            self.assertEqual(r["Content-Type"], "text/csv")
        self.assertEqual(self.client.get("/reports/nope/").status_code, 404)
        r = self.client.get("/reports/sustainability/?from=2026-01-01&to=2099-01-01")
        self.assertContains(r, "24,600 kg")          # received: 12,300 x 2 lots
        self.assertContains(r, "9,600 kg")           # finished feed produced
        self.assertContains(r, "39.0%")              # 9,600 / 24,600
        self.assertContains(r, 'value="2026-01-01"')  # date filter keeps ISO value

    def test_purchase_pages_and_roles(self):
        self.client.login(username="purchase", password="Test-pass-123")
        for name in ["purchase", "claims"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertEqual(self.client.get(reverse("bills")).status_code, 200)
        self.assertEqual(self.client.get(reverse("credit")).status_code, 403)
        self.client.post("/purchase/", {"supplier": self.sup.pk, "item": self.bis.pk, "qty_kg": "5000", "rate": "4.5"})
        po = m.PurchaseOrder.objects.get()
        self.client.post(f"/purchase/{po.pk}/")                         # creator tries to approve (page shows no form to them)
        po.refresh_from_db()
        self.assertEqual(po.status, "draft")
        self.client.login(username="finance", password="Test-pass-123")
        self.client.post(f"/purchase/{po.pk}/")
        po.refresh_from_db()
        self.assertEqual(po.status, "approved")
        c = svc.raise_claim(self.user, self.receive().lot, "quality", 100, 450)
        self.client.post(f"/claims/{c.pk}/", {"settle": "1"})
        c.refresh_from_db()
        self.assertEqual(c.status, "settled")


class GstTests(FlowBase):
    def test_gst_split_rules(self):
        self.assertEqual(svc.gst_split(10000, 5, "27", "27"), (D("250.00"), D("250.00"), D("0.00")))
        self.assertEqual(svc.gst_split(10000, 5, "27", "29"), (D("0.00"), D("0.00"), D("500.00")))
        self.assertEqual(svc.gst_split(10000, 0, "", ""), (D("0.00"), D("0.00"), D("0.00")))       # no GST, no state needed
        self.assertEqual(svc.gst_split("333.33", 5, "27", "27"), (D("8.34"), D("8.33"), D("0.00")))  # tax 16.67 (half up); the two halves always add up to it
        with self.assertRaises(ValidationError):
            svc.gst_split(10000, 5, "27", "")

    def sale(self, state, rate=5, hsn="2309"):
        rn = m.Item.objects.get(code="FG-RN")
        rn.gst_rate_pct, rn.hsn = D(rate), hsn
        rn.save()
        self.cust.state_code = state
        self.cust.save()
        lot = self.released_lot()
        b = self.make_batch(lot)
        svc.record_inspection(self.user, b.output_lot, GOOD_RN, "release")
        so = svc.create_sales_order(self.user, self.cust, rn, 4000, 25)
        return so, b.output_lot

    def send(self, so, fg):
        return svc.dispatch_goods(self.user, so, [(fg, 100)], vehicle_reg="V", driver="", tare_kg=7000, gross_kg=11000, location=self.fgw)

    def test_intra_state_invoice_has_cgst_sgst(self):
        dc = self.send(*self.sale("27"))                      # 4,000 kg x 25 = 100,000 taxable
        self.assertEqual((dc.taxable_value, dc.cgst, dc.sgst, dc.igst, dc.amount), (D("100000.00"), D("2500.00"), D("2500.00"), D("0.00"), D("105000.00")))
        p = m.TallyOutbox.objects.get(erp_doc_id=dc.pk).payload
        self.assertEqual((p["amount"], p["taxable"], p["cgst"], p["igst"]), ("105000.00", "100000.00", "2500.00", "0.00"))

    def test_inter_state_invoice_has_igst(self):
        dc = self.send(*self.sale("29"))
        self.assertEqual((dc.cgst, dc.sgst, dc.igst, dc.amount), (D("0.00"), D("0.00"), D("5000.00"), D("105000.00")))

    def test_missing_customer_state_or_hsn_blocks_invoice_and_rolls_back(self):
        so, fg = self.sale("", rate=5)
        with self.assertRaises(ValidationError):
            self.send(so, fg)
        self.assertEqual((m.Dispatch.objects.count(), svc.stock_on_hand(fg)), (0, D("9600")))
        self.cust.state_code = "27"
        self.cust.save()
        item = fg.item
        item.hsn = ""
        item.save()
        with self.assertRaises(ValidationError):
            self.send(so, fg)

    def test_outstanding_and_credit_use_invoice_total_with_gst(self):
        dc = self.send(*self.sale("27"))
        self.assertEqual(svc.customer_outstanding(self.cust), D("105000.00"))
        rn = m.Item.objects.get(code="FG-RN")
        self.cust.credit_limit = D("200000")
        self.cust.save()
        self.assertEqual(svc.create_sales_order(self.user, self.cust, rn, 3000, 25).status, "open")   # 105,000 + 78,750 < 200,000 (old order still open)
        self.assertEqual(svc.create_sales_order(self.user, self.cust, rn, 3000, 25).status, "credit_hold")

    def test_invoice_page(self):
        dc = self.send(*self.sale("27"))
        self.client.login(username="dispatch", password="Test-pass-123")
        r = self.client.get(f"/dispatches/{dc.pk}/invoice/")
        self.assertContains(r, dc.invoice_no)
        self.assertContains(r, "105,000.00")
        self.assertContains(r, "2,500.00")
        self.assertContains(r, "2309")


class MaintenanceTests(FlowBase):
    def setUp(self):
        self.asset = m.Asset.objects.get(code="MILL-1")
        self.tech = User.objects.get(username="maintenance")

    def test_breakdown_downtime_and_kpis(self):
        from datetime import timedelta
        from django.utils import timezone
        t0 = timezone.now() - timedelta(hours=5)
        o = svc.log_breakdown(self.tech, self.asset, "Belt snapped", opened_at=t0)
        self.assertEqual(svc.maintenance_kpis()["open_breakdowns"], 1)
        with self.assertRaises(ValidationError):
            svc.close_maintenance(self.tech, o, " ")                       # action required
        with self.assertRaises(ValidationError):
            svc.close_maintenance(self.tech, o, "Replaced belt", closed_at=t0 - timedelta(hours=1))
        svc.close_maintenance(self.tech, o, "Replaced belt", "Ramesh", "V-belt x2", 1200, closed_at=t0 + timedelta(hours=3, minutes=30))
        self.assertEqual(o.downtime_hours, D("3.50"))
        k = svc.maintenance_kpis()
        self.assertEqual((k["open_breakdowns"], k["breakdowns"], k["downtime_hours"], k["mttr_hours"]), (0, 1, D("3.50"), D("3.50")))
        with self.assertRaises(ValidationError):
            svc.close_maintenance(self.tech, o, "again")

    def test_preventive_schedule_due_and_overdue(self):
        from datetime import date, timedelta
        p = m.PMSchedule.objects.create(asset=self.asset, task="Greasing", every_days=10, start_date=date.today() - timedelta(days=3))
        self.assertIn(p, svc.maintenance_kpis()["overdue_pm"])
        svc.complete_pm(self.tech, p)
        p.refresh_from_db()
        self.assertEqual(p.next_due, date.today() + timedelta(days=10))
        self.assertNotIn(p, svc.maintenance_kpis()["overdue_pm"])
        self.assertTrue(m.MaintenanceOrder.objects.filter(kind="preventive", asset=self.asset).exists())

    def test_screens_and_roles(self):
        self.client.login(username="maintenance", password="Test-pass-123")
        self.assertEqual(self.client.get("/maintenance/").status_code, 200)
        self.client.post("/maintenance/", {"asset": self.asset.pk, "description": "Motor overheating"})
        o = m.MaintenanceOrder.objects.get()
        self.client.post(f"/maintenance/{o.pk}/", {"action_taken": "Cleaned vents", "technician": "S", "cost": "0"})
        o.refresh_from_db()
        self.assertFalse(o.is_open)
        self.assertContains(self.client.get("/maintenance/"), "Motor overheating")
        self.client.login(username="sales", password="Test-pass-123")
        self.assertEqual(self.client.get("/maintenance/").status_code, 403)
        self.client.login(username="production", password="Test-pass-123")
        self.assertEqual(self.client.get("/maintenance/").status_code, 200)         # production can log faults
        self.assertEqual(self.client.get(f"/maintenance/{o.pk}/").status_code, 403)  # but not close them


class QuotationTests(FlowBase):
    def setUp(self):
        from datetime import date, timedelta
        self.rn = m.Item.objects.get(code="FG-RN")
        self.rn.list_price_per_kg = D("30")
        self.rn.save()
        self.sales = User.objects.get(username="sales")
        self.valid = date.today() + timedelta(days=7)

    def quote(self, rate):
        return svc.create_quotation(self.sales, self.cust, self.rn, 1000, rate, self.valid)

    def test_discount_policy(self):
        self.assertEqual(self.quote(29).status, "approved")          # 3.3% below list: within the 5% allowance
        self.assertEqual(self.quote(28.5).status, "approved")        # exactly 5% below
        self.assertEqual(self.quote(27).status, "needs_approval")    # 10% below

    def test_approval_four_eyes_and_conversion(self):
        q = self.quote(27)
        with self.assertRaises(ValidationError):
            svc.convert_quotation(self.sales, q)                     # not approved yet
        with self.assertRaises(ValidationError):
            svc.decide_quotation(self.sales, q, True)                # creator cannot approve
        svc.decide_quotation(self.user, q, True)
        so = svc.convert_quotation(self.sales, q)
        q.refresh_from_db()
        self.assertEqual((q.status, q.so, so.customer_po), ("converted", so, q.doc_no))
        with self.assertRaises(ValidationError):
            svc.convert_quotation(self.sales, q)                     # only once

    def test_expired_quote_cannot_convert_and_past_date_rejected(self):
        from datetime import date, timedelta
        with self.assertRaises(ValidationError):
            svc.create_quotation(self.sales, self.cust, self.rn, 100, 30, date.today() - timedelta(days=1))
        q = self.quote(30)
        q.valid_until = date.today() - timedelta(days=1)
        q.save()
        with self.assertRaises(ValidationError):
            svc.convert_quotation(self.sales, q)

    def test_rejected_quote_cannot_convert(self):
        q = self.quote(20)
        svc.decide_quotation(self.user, q, False)
        with self.assertRaises(ValidationError):
            svc.convert_quotation(self.sales, q)


class ReturnTests(FlowBase):
    def setUp(self):
        rn = m.Item.objects.get(code="FG-RN")
        rn.gst_rate_pct, rn.hsn = D("5"), "2309"
        rn.save()
        self.cust.state_code = "27"
        self.cust.save()
        lot = self.released_lot()
        self.batch = self.make_batch(lot)
        self.fg = self.batch.output_lot
        svc.record_inspection(self.user, self.fg, GOOD_RN, "release")
        so = svc.create_sales_order(self.user, self.cust, rn, 4000, 25)
        self.dc = svc.dispatch_goods(self.user, so, [(self.fg, 100)], vehicle_reg="V", driver="", tare_kg=7000, gross_kg=11000, location=self.fgw)
        self.sales = User.objects.get(username="sales")
        self.qc = User.objects.get(username="qc")

    def test_register_limits(self):
        with self.assertRaises(ValidationError):
            svc.register_return(self.sales, self.dc, self.fg, 4001, "bad")      # more than dispatched
        with self.assertRaises(ValidationError):
            svc.register_return(self.sales, self.dc, self.fg, 100, " ")         # reason needed
        svc.register_return(self.sales, self.dc, self.fg, 1000, "Caking")
        with self.assertRaises(ValidationError):
            svc.register_return(self.sales, self.dc, self.fg, 3500, "again")    # only 3,000 left to return

    def test_nothing_returns_to_stock_before_qc_and_restock_adds_back(self):
        before = svc.stock_on_hand(self.fg)
        r = svc.register_return(self.sales, self.dc, self.fg, 400, "Wrong product")
        self.assertEqual(svc.stock_on_hand(self.fg), before)
        with self.assertRaises(ValidationError):
            svc.decide_return(self.qc, r, "restock", "", None)                  # location required
        svc.decide_return(self.qc, r, "restock", "Sealed bags, fit", self.fgw)
        self.assertEqual(svc.stock_on_hand(self.fg), before + D("400"))
        with self.assertRaises(ValidationError):
            svc.decide_return(self.qc, r, "dispose", "x")                       # decided once only

    def test_dispose_does_not_touch_stock_and_needs_note(self):
        before = svc.stock_on_hand(self.fg)
        r = svc.register_return(self.sales, self.dc, self.fg, 400, "Mould")
        with self.assertRaises(ValidationError):
            svc.decide_return(self.qc, r, "dispose", "")
        svc.decide_return(self.qc, r, "dispose", "Mouldy, destroyed")
        self.assertEqual(svc.stock_on_hand(self.fg), before)

    def test_held_lot_cannot_be_restocked(self):
        r = svc.register_return(self.sales, self.dc, self.fg, 400, "Complaint")
        svc.recall_batch(self.qc, self.batch, "contamination suspected")
        with self.assertRaises(ValidationError):
            svc.decide_return(self.qc, r, "restock", "", self.fgw)

    def test_credit_note_amount_gst_and_outstanding(self):
        self.assertEqual(svc.customer_outstanding(self.cust), D("105000.00"))
        r = svc.register_return(self.sales, self.dc, self.fg, 400, "Caking")    # 400 kg x 25 = 10,000 taxable
        with self.assertRaises(ValidationError):
            svc.issue_credit_note(self.user, r)                                 # QC must decide first
        svc.decide_return(self.qc, r, "dispose", "Caked")
        cn = svc.issue_credit_note(self.user, r)
        self.assertEqual((cn.taxable_value, cn.cgst, cn.sgst, cn.igst, cn.amount), (D("10000.00"), D("250.00"), D("250.00"), D("0.00"), D("10500.00")))
        self.assertEqual(svc.customer_outstanding(self.cust), D("94500.00"))
        self.assertTrue(m.TallyOutbox.objects.filter(voucher_type="Credit Note", erp_doc_id=cn.pk).exists())
        with self.assertRaises(ValidationError):
            svc.issue_credit_note(self.user, r)                                 # only once

    def test_replace_closes_without_credit(self):
        r = svc.register_return(self.sales, self.dc, self.fg, 400, "Short weight")
        svc.decide_return(self.qc, r, "replace", "Send replacement bags")
        r.refresh_from_db()
        self.assertEqual(r.status, "closed")
        with self.assertRaises(ValidationError):
            svc.issue_credit_note(self.user, r)


class SupplierReturnTests(FlowBase):
    def test_only_rejected_lots_and_quantity_limits(self):
        lot = self.receive().lot
        with self.assertRaises(ValidationError):
            svc.return_rejected_material(self.user, lot, 100, "return", "", self.quar)   # still in quarantine, not rejected
        svc.record_inspection(self.user, lot, {**GOOD_RM, "aflatoxin": "50"}, "reject", reason="aflatoxin")
        with self.assertRaises(ValidationError):
            svc.return_rejected_material(self.user, lot, 99999, "return", "", self.quar)
        svc.return_rejected_material(self.user, lot, 12300, "return", "Sent back on MH12", self.quar)
        self.assertEqual(svc.stock_on_hand(lot), D("0"))
        self.assertEqual(m.SupplierReturn.objects.count(), 1)


class NewScreenTests(FlowBase):
    def test_pages_and_form_flow(self):
        from datetime import date, timedelta
        rn = m.Item.objects.get(code="FG-RN")
        rn.list_price_per_kg = D("30")
        rn.save()
        self.client.login(username="sales", password="Test-pass-123")
        for name in ["quotations", "returns"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        r = self.client.post("/quotations/", {"customer": self.cust.pk, "item": rn.pk, "qty_kg": "500", "rate_per_kg": "20",
                                              "valid_until": (date.today() + timedelta(days=5)).isoformat()}, follow=True)
        q = m.Quotation.objects.get()
        self.assertEqual(q.status, "needs_approval")
        self.client.post(f"/quotations/{q.pk}/", {"approve": "1"})              # sales user is not Management
        q.refresh_from_db()
        self.assertEqual(q.status, "needs_approval")
        self.client.login(username="management", password="Test-pass-123")
        self.client.post(f"/quotations/{q.pk}/", {"approve": "1"})
        q.refresh_from_db()
        self.assertEqual(q.status, "approved")
        self.client.login(username="sales", password="Test-pass-123")
        self.client.post(f"/quotations/{q.pk}/", {"convert": "1"})
        self.assertEqual(m.SalesOrder.objects.count(), 1)
        self.client.login(username="stores", password="Test-pass-123")
        self.assertEqual(self.client.get("/supplier-returns/").status_code, 200)
        self.assertEqual(self.client.get("/quotations/").status_code, 403)


class DemoScriptTest(TestCase):
    """Follows docs/DEMO_SCRIPT.md step by step with its exact inputs; the numbers quoted there are asserted here."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", password="Test-pass-123", verbosity=0)
        rn = m.Item.objects.get(code="FG-RN")
        rn.gst_rate_pct, rn.hsn, rn.list_price_per_kg = D("5"), "2309", D("30")
        rn.save()
        cust = m.Party.objects.get(name="Hindustan Feeds")
        cust.state_code, cust.credit_limit = "27", D("1000000")
        cust.save()

    def go(self, user):
        self.client.login(username=user, password="Test-pass-123")

    def test_demo_script(self):
        sup, bis = m.Party.objects.get(name="Parle Products"), m.Item.objects.get(code="RM-BIS")
        quar, line, fgw = (m.Location.objects.get(code=c) for c in ("QUAR", "LINE1", "FGW"))
        rn, cust = m.Item.objects.get(code="FG-RN"), m.Party.objects.get(name="Hindustan Feeds")

        # 1. Gate and weighbridge
        self.go("security")
        r = self.client.post("/receive/", {"supplier": sup.pk, "item": bis.pk, "vehicle_reg": "MH42AB1204", "driver": "Ramesh",
                                           "gross_kg": "18500", "tare_kg": "6200", "location": quar.pk}, follow=True)
        self.assertContains(r, "LOT-00001")
        self.assertContains(r, "(12300 kg)")
        lot = m.Lot.objects.get(lot_no="LOT-00001")
        self.assertEqual(lot.qc_status, "quarantine")

        # 2. QC blocks a failing lot, then releases a passing one
        self.go("qc")
        r = self.client.post(f"/qc/{lot.pk}/", {"p_moisture": "11.5", "p_sand_silica": "1.2", "p_aflatoxin": "25", "decision": "release"}, follow=True)
        self.assertContains(r, "Cannot release")
        lot.refresh_from_db()
        self.assertEqual(lot.qc_status, "quarantine")
        self.client.post(f"/qc/{lot.pk}/", {"p_moisture": "11.5", "p_sand_silica": "1.2", "p_aflatoxin": "12", "decision": "release"})
        lot.refresh_from_db()
        self.assertEqual(lot.qc_status, "released")

        # 3. Production
        self.go("production")
        self.client.post("/production/", {"recipe": m.Recipe.objects.get(product=rn).pk, "target_kg": "10000"})
        order = m.ProductionOrder.objects.get()
        fs = {"form-TOTAL_FORMS": "4", "form-INITIAL_FORMS": "0", "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "1000", "form-0-lot": lot.pk, "form-0-qty_kg": "10000"}
        r = self.client.post("/batches/new/", {"order": order.pk, "output_kg": "9600", "reject_kg": "0", "location": line.pk, **fs}, follow=True)
        self.assertContains(r, "BAT-00001")
        self.assertContains(r, "240 bags")
        self.assertContains(r, "yield 96.0%")
        batch = m.ProductionBatch.objects.get()
        self.assertFalse(batch.variance_flag)

        # 4. Finished batch release
        self.go("qc")
        self.client.post(f"/qc/{batch.output_lot_id}/", {"p_fat": "8.4", "p_protein": "10.2", "p_fibre": "10", "p_moisture": "10.5", "p_sand_silica": "1", "p_aflatoxin": "3", "decision": "release"})
        batch.output_lot.refresh_from_db()
        self.assertEqual(batch.output_lot.qc_status, "released")

        # 5. Sales order
        self.go("sales")
        self.client.post("/sales/", {"customer": cust.pk, "item": rn.pk, "qty_kg": "4000", "rate_per_kg": "25"})
        so = m.SalesOrder.objects.get()
        self.assertEqual(so.status, "open")

        # 6. Dispatch: wrong weight is refused, right weight succeeds
        self.go("dispatch")
        fg = batch.output_lot
        base = {"so": so.pk, "vehicle_reg": "MH12XY3456", "driver": "Suresh", "tare_kg": "7000", "location": fgw.pk,
                "form-TOTAL_FORMS": "3", "form-INITIAL_FORMS": "0", "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "1000", "form-0-lot": fg.pk, "form-0-bags": "100"}
        r = self.client.post("/dispatch/new/", {**base, "gross_kg": "10500"}, follow=True)
        self.assertContains(r, "differs from loaded")
        self.assertEqual(m.Dispatch.objects.count(), 0)
        r = self.client.post("/dispatch/new/", {**base, "gross_kg": "11000"}, follow=True)
        self.assertContains(r, "INV-00001")
        dc = m.Dispatch.objects.get()
        self.assertEqual((dc.taxable_value, dc.cgst, dc.sgst, dc.igst, dc.amount), (D("100000.00"), D("2500.00"), D("2500.00"), D("0.00"), D("105000.00")))
        r = self.client.get(f"/dispatches/{dc.pk}/invoice/")
        self.assertContains(r, "105,000.00")

        # 7. Traceability
        self.go("qc")
        r = self.client.get("/trace/?code=BAT-00001")
        for text in ("Parle Products", "MH42AB1204", "Hindustan Feeds"):
            self.assertContains(r, text)

        # 8. Finance: Tally queue and batch cost
        self.go("finance")
        self.assertContains(self.client.get("/tally/"), "INV-00001")
        c = svc.batch_cost(batch)
        self.assertEqual((c["material"], c["packaging"], c["conversion"], c["total"], c["per_kg"], c["per_mt"]),
                         (D("20000.00"), D("1440.00"), D("33600.00"), D("55040.00"), D("5.73"), D("5730.00")))
        self.assertContains(self.client.get("/costing/"), "5.73")

        # 9. Recall (optional segment)
        self.go("qc")
        r = self.client.post("/recall/", {"batch": batch.pk, "reason": "Demo: suspected contamination"}, follow=True)
        self.assertContains(r, "1 dispatch(es) affected")
        fg.refresh_from_db()
        self.assertEqual(fg.qc_status, "held")


class ConfigGuardTests(TestCase):
    def run_settings(self, env):
        import os, subprocess, sys
        code = ("import os,django;os.environ['DJANGO_SETTINGS_MODULE']='config.settings';django.setup();"
                "from django.conf import settings;print('OK', settings.DEBUG, len(settings.CONFIG_ERRORS))")
        base = {k: v for k, v in os.environ.items() if k not in ("DJANGO_SECRET_KEY", "DATABASE_URL", "POSTGRES_URL", "VERCEL", "DJANGO_DEBUG", "DB_ENGINE")}
        return subprocess.run([sys.executable, "-c", code], env={**base, **env}, capture_output=True, text=True, cwd=str(__import__("django").conf.settings.BASE_DIR))

    def test_build_does_not_crash_when_vercel_settings_are_missing(self):
        r = self.run_settings({"VERCEL": "1"})          # what Vercel's build step does with nothing configured
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        self.assertEqual(r.stdout.strip(), "OK False 2")  # debug off, two problems reported

    def test_fully_configured_has_no_errors(self):
        r = self.run_settings({"VERCEL": "1", "DJANGO_SECRET_KEY": "k", "DATABASE_URL": "postgresql://u:p@localhost:5432/d"})
        self.assertEqual(r.stdout.strip(), "OK False 0", r.stderr[-400:])

    def test_unconfigured_site_answers_503_with_instructions_and_never_serves_pages(self):
        from django.test import override_settings
        with override_settings(CONFIG_ERRORS=["DJANGO_SECRET_KEY is not set (use any long random string)."]):
            r = self.client.get("/accounts/login/")
            self.assertEqual(r.status_code, 503)
            self.assertContains(r, "DJANGO_SECRET_KEY", status_code=503)
            self.assertEqual(self.client.get("/").status_code, 503)
        self.assertEqual(self.client.get("/accounts/login/").status_code, 200)


class LoginPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User.objects.create_user("tester", password="Good-pass-123")

    def test_login_page_is_standalone_with_farm_artwork(self):
        r = self.client.get("/accounts/login/")
        self.assertContains(r, "Welcome back")
        self.assertContains(r, "<svg")                       # inline farm scene, no external image needed
        self.assertContains(r, "Vision for Good Nutrition")
        self.assertNotContains(r, "Gate and weighbridge")    # no app menu before sign-in

    def test_wrong_password_shows_friendly_error(self):
        r = self.client.post("/accounts/login/", {"username": "tester", "password": "nope"})
        self.assertContains(r, "Wrong username or password")

    def test_sign_in_redirects_and_keeps_next(self):
        r = self.client.post("/accounts/login/", {"username": "tester", "password": "Good-pass-123", "next": "/lots/"})
        self.assertRedirects(r, "/lots/", fetch_redirect_response=False)
        self.client.logout()
        r = self.client.post("/accounts/login/", {"username": "tester", "password": "Good-pass-123"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)


class SeedHistoryTests(TestCase):
    def test_history_seeds_every_area_and_is_idempotent(self):
        from django.core.management import call_command
        call_command("seed_demo", verbosity=0)
        call_command("seed_history", verbosity=0)
        for model in (m.Grn, m.Inspection, m.ProductionBatch, m.SalesOrder, m.Dispatch, m.Receipt, m.Expense, m.MaintenanceOrder,
                      m.PurchaseBill, m.StockCount, m.Quotation, m.TallyOutbox, m.SupplierClaim):
            self.assertTrue(model.objects.exists(), model.__name__)
        n = m.Grn.objects.count()
        call_command("seed_history", verbosity=0)
        self.assertEqual(m.Grn.objects.count(), n)
        # back-dated across the period, and genealogy intact
        self.assertGreater((timezone.now() - m.Dispatch.objects.order_by("created").first().created).days, 30)
        b = m.ProductionBatch.objects.first()
        self.assertTrue(b.consumption.exists())

    def test_dashboard_draws_charts_with_data(self):
        call_command("seed_demo", verbosity=0)
        call_command("seed_history", verbosity=0)
        u = User.objects.create_superuser("boss", password="x-Pass-12345")
        self.client.force_login(u)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Production and dispatch")
        self.assertGreaterEqual(r.content.decode().count('class="chart"'), 5)
        self.assertNotContains(r, "No data yet")
        self.assertContains(r, "Sales this month")

    def test_web_loader_fills_empty_system_in_steps_and_refuses_when_data_exists(self):
        u = User.objects.create_superuser("root", password="x-Pass-12345")
        self.client.force_login(u)
        n = 60
        t = 0
        for _ in range(40):
            r = self.client.post("/demo-data/step/", {"from_back": n, "tail": t})
            self.assertEqual(r.status_code, 200, r.content)
            j = r.json()
            if j["done"]:
                break
            n, t = j["next"], j["next_tail"]
        self.assertTrue(j["done"])
        self.assertTrue(m.PurchaseBill.objects.exists())
        self.assertGreater(m.Dispatch.objects.count(), 20)
        self.assertTrue(m.Quotation.objects.exists() and m.MaintenanceOrder.objects.exists() and m.SalesReturn.objects.exists())
        self.assertEqual(self.client.post("/demo-data/step/", {"from_back": 60}).status_code, 409)
        self.assertContains(self.client.get("/demo-data/"), "Demo data is loaded and complete")
        clerk = User.objects.create_user("clerk", password="x-Pass-12345")
        self.client.force_login(clerk)
        self.assertEqual(self.client.get("/demo-data/").status_code, 403)

    def test_half_finished_load_can_be_completed(self):
        u = User.objects.create_superuser("root2", password="x-Pass-12345")
        self.client.force_login(u)
        call_command("seed_demo", verbosity=0)
        call_command("seed_history", from_back=60, to_back=1, no_tail=True, verbosity=0)
        call_command("seed_history", from_back=0, to_back=0, no_tail=True, verbosity=0)
        self.assertFalse(m.Quotation.objects.exists())
        self.assertContains(self.client.get("/demo-data/"), "Complete the remaining sections")
        for t in (1, 2, 3, 4):
            self.assertEqual(self.client.post("/demo-data/step/", {"tail": t}).status_code, 200)
        self.assertTrue(m.Quotation.objects.exists() and m.PurchaseBill.objects.exists() and m.MaintenanceOrder.objects.exists())
        self.assertContains(self.client.get("/demo-data/"), "complete")

    def test_icons_and_whatsapp_links_render(self):
        call_command("seed_demo", verbosity=0)
        call_command("seed_history", verbosity=0)
        self.client.force_login(User.objects.create_superuser("boss3", password="x-Pass-12345"))
        for url in ("/dispatches/", "/credit/", "/quotations/", "/purchase/", "/"):
            r = self.client.get(url)
            self.assertContains(r, "https://wa.me/?text=", msg_prefix=url)
            self.assertContains(r, "<svg", msg_prefix=url)
        inv = m.Dispatch.objects.first()
        r = self.client.get(f"/dispatches/{inv.pk}/invoice/")
        self.assertContains(r, "Send on WhatsApp")
        self.assertContains(r, "Print invoice")
        self.assertNotContains(r, "0 records")
