from decimal import Decimal as D

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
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
