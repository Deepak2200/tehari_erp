-- Taheri Enterprises ERP: core database schema (PostgreSQL 14+)
-- Draft for discovery. Names, types and rules to be validated with the client.
-- Principle: ERP owns quantities, lots, production, QC and dispatch. Tally owns ledgers and posted vouchers.

CREATE SCHEMA IF NOT EXISTS erp;
SET search_path = erp;

-- =========================================================
-- 1. ACCESS AND AUDIT
-- =========================================================
CREATE TABLE plant      (id serial PRIMARY KEY, code text UNIQUE NOT NULL, name text NOT NULL, kind text CHECK (kind IN ('plant','office')), address text);
CREATE TABLE app_user   (id serial PRIMARY KEY, username text UNIQUE NOT NULL, full_name text NOT NULL, mobile text, email text,
                         plant_id int REFERENCES plant, active boolean NOT NULL DEFAULT true, password_hash text NOT NULL);
CREATE TABLE app_role   (id serial PRIMARY KEY, name text UNIQUE NOT NULL);
CREATE TABLE user_role  (user_id int REFERENCES app_user, role_id int REFERENCES app_role, PRIMARY KEY (user_id, role_id));
CREATE TABLE role_permission (role_id int REFERENCES app_role, module text, action text, PRIMARY KEY (role_id, module, action));

CREATE TABLE approval_rule (id serial PRIMARY KEY, doc_type text NOT NULL, min_value numeric, max_value numeric,
                            item_type text, level_no int NOT NULL, approver_role_id int REFERENCES app_role, escalate_after_hours int);
CREATE TABLE approval_request (id bigserial PRIMARY KEY, doc_type text NOT NULL, doc_id bigint NOT NULL, level_no int NOT NULL,
                            requested_by int REFERENCES app_user, approver_id int REFERENCES app_user,
                            status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','escalated')),
                            comment text, requested_at timestamptz DEFAULT now(), decided_at timestamptz);

-- Append-only audit log. Revoke UPDATE/DELETE from application role.
CREATE TABLE audit_log (id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), user_id int REFERENCES app_user,
                        entity text NOT NULL, entity_id bigint NOT NULL, action text NOT NULL, old_value jsonb, new_value jsonb);

CREATE TABLE doc_series (id serial PRIMARY KEY, doc_type text NOT NULL, plant_id int REFERENCES plant, fin_year text NOT NULL,
                         prefix text NOT NULL, next_no int NOT NULL DEFAULT 1, UNIQUE (doc_type, plant_id, fin_year));

-- =========================================================
-- 2. MASTERS
-- =========================================================
CREATE TABLE location (id serial PRIMARY KEY, plant_id int NOT NULL REFERENCES plant, code text NOT NULL,
                       kind text CHECK (kind IN ('warehouse','zone','bay','quarantine','line')), parent_id int REFERENCES location,
                       capacity_kg numeric, UNIQUE (plant_id, code));

CREATE TABLE uom (id serial PRIMARY KEY, code text UNIQUE NOT NULL);
CREATE TABLE item (id serial PRIMARY KEY, code text UNIQUE NOT NULL, name text NOT NULL,
                   item_type text NOT NULL CHECK (item_type IN ('raw','packaging','wip','finished','scrap','rejected','spare')),
                   base_uom_id int NOT NULL REFERENCES uom, hsn text, shelf_life_days int, storage_condition text,
                   reorder_level numeric, min_level numeric, max_level numeric, tally_item_ref text, active boolean DEFAULT true);
CREATE TABLE item_uom_conversion (item_id int REFERENCES item, from_uom_id int REFERENCES uom, factor_to_base numeric NOT NULL,
                                  PRIMARY KEY (item_id, from_uom_id));   -- e.g. bag = 40 kg

CREATE TABLE party (id serial PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('supplier','customer','transporter')),
                    name text NOT NULL, gstin text, pan text, credit_limit numeric, credit_days int,
                    approved boolean NOT NULL DEFAULT false, tally_ledger_ref text, active boolean DEFAULT true);
CREATE TABLE party_site (id serial PRIMARY KEY, party_id int NOT NULL REFERENCES party, label text, address text, city text, is_collection_site boolean DEFAULT false);
CREATE TABLE supplier_category (party_id int REFERENCES party, item_id int REFERENCES item, PRIMARY KEY (party_id, item_id));
CREATE TABLE vehicle (id serial PRIMARY KEY, reg_no text UNIQUE NOT NULL, transporter_id int REFERENCES party, capacity_kg numeric);
CREATE TABLE price_list (id serial PRIMARY KEY, item_id int REFERENCES item, customer_id int REFERENCES party,
                         rate numeric NOT NULL, freight_per_kg numeric DEFAULT 0, valid_from date NOT NULL, valid_to date);
CREATE TABLE reason_code (id serial PRIMARY KEY, kind text NOT NULL, code text NOT NULL, description text, UNIQUE (kind, code));
CREATE TABLE cost_centre (id serial PRIMARY KEY, code text UNIQUE NOT NULL, name text NOT NULL);

-- =========================================================
-- 3. PROCUREMENT
-- =========================================================
CREATE TABLE supplier_offer (id bigserial PRIMARY KEY, supplier_id int REFERENCES party, site_id int REFERENCES party_site, item_id int REFERENCES item,
                             est_qty_kg numeric, pickup_date date, status text DEFAULT 'offered' CHECK (status IN ('offered','scheduled','collected','cancelled')));
CREATE TABLE purchase_requisition (id bigserial PRIMARY KEY, doc_no text UNIQUE, item_id int REFERENCES item, qty_kg numeric NOT NULL,
                             need_date date, source text CHECK (source IN ('plan','reorder','manual')), status text DEFAULT 'draft', requested_by int REFERENCES app_user);
CREATE TABLE purchase_order (id bigserial PRIMARY KEY, doc_no text UNIQUE NOT NULL, supplier_id int NOT NULL REFERENCES party, site_id int REFERENCES party_site,
                             order_date date NOT NULL, terms text, status text DEFAULT 'draft' CHECK (status IN ('draft','approved','partial','closed','cancelled')),
                             version int NOT NULL DEFAULT 1, zero_cost_approved boolean DEFAULT false);
CREATE TABLE purchase_order_line (id bigserial PRIMARY KEY, po_id bigint NOT NULL REFERENCES purchase_order, item_id int NOT NULL REFERENCES item,
                             qty_kg numeric NOT NULL, rate numeric NOT NULL DEFAULT 0, tax_pct numeric DEFAULT 0, received_kg numeric DEFAULT 0);
CREATE TABLE supplier_claim (id bigserial PRIMARY KEY, lot_id bigint, po_id bigint REFERENCES purchase_order, claim_type text, qty_kg numeric,
                             deduction_amount numeric, disposition text, status text DEFAULT 'open');
CREATE TABLE purchase_bill (id bigserial PRIMARY KEY, supplier_id int REFERENCES party, bill_no text NOT NULL, bill_date date, po_id bigint REFERENCES purchase_order,
                            amount numeric, match_status text CHECK (match_status IN ('matched','mismatch','approved_exception')), UNIQUE (supplier_id, bill_no));

-- =========================================================
-- 4. GATE, WEIGHBRIDGE, RECEIVING
-- =========================================================
CREATE TABLE gate_pass (id bigserial PRIMARY KEY, direction text NOT NULL CHECK (direction IN ('in','out')), vehicle_id int REFERENCES vehicle,
                        driver_name text, party_id int REFERENCES party, ref_doc_type text, ref_doc_id bigint, in_time timestamptz DEFAULT now(), out_time timestamptz);
CREATE TABLE weighment (id bigserial PRIMARY KEY, gate_pass_id bigint NOT NULL REFERENCES gate_pass, slip_no text UNIQUE,
                        gross_kg numeric, tare_kg numeric, net_kg numeric GENERATED ALWAYS AS (gross_kg - tare_kg) STORED,
                        locked boolean DEFAULT false, source text DEFAULT 'manual' CHECK (source IN ('manual','device')),
                        CHECK (gross_kg IS NULL OR tare_kg IS NULL OR gross_kg > tare_kg));

-- =========================================================
-- 5. LOTS AND INVENTORY (the traceability spine)
-- =========================================================
-- One lot per received consignment (or per produced batch). QC status gates every issue and sale.
CREATE TABLE lot (id bigserial PRIMARY KEY, lot_no text UNIQUE NOT NULL, item_id int NOT NULL REFERENCES item,
                  origin text NOT NULL CHECK (origin IN ('receipt','production')),
                  supplier_id int REFERENCES party, po_id bigint REFERENCES purchase_order, weighment_id bigint REFERENCES weighment,
                  supplier_batch text, received_on date, mfg_date date, expiry_date date,
                  qc_status text NOT NULL DEFAULT 'quarantine' CHECK (qc_status IN ('quarantine','released','held','rejected')),
                  parent_lot_id bigint REFERENCES lot);        -- set when a lot is split
CREATE TABLE grn (id bigserial PRIMARY KEY, doc_no text UNIQUE NOT NULL, po_id bigint REFERENCES purchase_order, weighment_id bigint REFERENCES weighment,
                  lot_id bigint NOT NULL REFERENCES lot, received_kg numeric NOT NULL, accepted_kg numeric, rejected_kg numeric, remarks text);

CREATE TABLE stock_ledger (id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), lot_id bigint NOT NULL REFERENCES lot,
                  location_id int NOT NULL REFERENCES location, qty_kg numeric NOT NULL,      -- +in / -out
                  txn_type text NOT NULL CHECK (txn_type IN ('receipt','transfer','prod_issue','prod_return','prod_output','dispatch','sales_return','adjustment','disposal')),
                  src_doc_type text NOT NULL, src_doc_id bigint NOT NULL, user_id int REFERENCES app_user);
-- Stock is derived from this ledger. Never UPDATE or DELETE rows; post a reversing entry.
CREATE VIEW stock_on_hand AS
  SELECT l.id AS lot_id, l.lot_no, l.item_id, s.location_id, l.qc_status, SUM(s.qty_kg) AS qty_kg
  FROM stock_ledger s JOIN lot l ON l.id = s.lot_id GROUP BY l.id, l.lot_no, l.item_id, s.location_id, l.qc_status HAVING SUM(s.qty_kg) <> 0;

CREATE TABLE reservation (id bigserial PRIMARY KEY, lot_id bigint REFERENCES lot, qty_kg numeric NOT NULL, for_doc_type text, for_doc_id bigint, released boolean DEFAULT false);
CREATE TABLE stock_count (id bigserial PRIMARY KEY, count_date date, location_id int REFERENCES location, status text DEFAULT 'open');
CREATE TABLE stock_count_line (id bigserial PRIMARY KEY, count_id bigint REFERENCES stock_count, lot_id bigint REFERENCES lot, book_kg numeric, actual_kg numeric, approved boolean DEFAULT false);

-- =========================================================
-- 6. QUALITY
-- =========================================================
CREATE TABLE spec (id serial PRIMARY KEY, item_id int NOT NULL REFERENCES item, version int NOT NULL, stage text CHECK (stage IN ('incoming','in_process','finished')),
                   effective_from date, approved_by int REFERENCES app_user, UNIQUE (item_id, stage, version));
CREATE TABLE spec_parameter (id serial PRIMARY KEY, spec_id int NOT NULL REFERENCES spec, parameter text NOT NULL,   -- moisture, protein, fat, fibre, sand_silica, aflatoxin
                   unit text, min_value numeric, max_value numeric, method text);
CREATE TABLE inspection (id bigserial PRIMARY KEY, lot_id bigint NOT NULL REFERENCES lot, spec_id int NOT NULL REFERENCES spec,
                   stage text, sample_id text, inspector_id int REFERENCES app_user, inspected_at timestamptz DEFAULT now(),
                   decision text CHECK (decision IN ('release','hold','partial','reject','retest')), reviewer_id int REFERENCES app_user, reason text);
CREATE TABLE inspection_result (id bigserial PRIMARY KEY, inspection_id bigint NOT NULL REFERENCES inspection, parameter text NOT NULL,
                   measured numeric, unit text, pass boolean);
CREATE TABLE ncr (id bigserial PRIMARY KEY, raised_on date DEFAULT current_date, lot_id bigint REFERENCES lot, description text, root_cause text,
                   corrective_action text, owner_id int REFERENCES app_user, due_date date, verified boolean DEFAULT false, status text DEFAULT 'open');
CREATE TABLE instrument (id serial PRIMARY KEY, name text, calibration_due date);

-- =========================================================
-- 7. PRODUCTION
-- =========================================================
CREATE TABLE recipe (id serial PRIMARY KEY, product_item_id int NOT NULL REFERENCES item, version int NOT NULL, effective_from date,
                   std_output_kg numeric, expected_loss_pct numeric, status text DEFAULT 'draft' CHECK (status IN ('draft','approved','retired')),
                   approved_by int REFERENCES app_user, UNIQUE (product_item_id, version));
CREATE TABLE recipe_line (id serial PRIMARY KEY, recipe_id int NOT NULL REFERENCES recipe, item_id int NOT NULL REFERENCES item,
                   pct numeric, qty_kg numeric, tolerance_pct numeric, is_alternative boolean DEFAULT false);
CREATE TABLE production_order (id bigserial PRIMARY KEY, doc_no text UNIQUE NOT NULL, recipe_id int NOT NULL REFERENCES recipe, target_kg numeric NOT NULL,
                   line_id int REFERENCES location, shift text, planned_start timestamptz, planned_end timestamptz,
                   status text DEFAULT 'planned' CHECK (status IN ('planned','released','running','reconciling','closed','cancelled')));
CREATE TABLE production_batch (id bigserial PRIMARY KEY, batch_no text UNIQUE NOT NULL, order_id bigint NOT NULL REFERENCES production_order,
                   output_lot_id bigint REFERENCES lot, input_kg numeric, output_kg numeric, rework_kg numeric, reject_kg numeric, process_loss_kg numeric, packaging_waste_kg numeric,
                   bags int, loose_kg numeric, status text DEFAULT 'open', closed_at timestamptz);
-- GENEALOGY: which source lots (and how much) went into each batch.
CREATE TABLE batch_consumption (id bigserial PRIMARY KEY, batch_id bigint NOT NULL REFERENCES production_batch, lot_id bigint NOT NULL REFERENCES lot,
                   qty_kg numeric NOT NULL, approved_deviation boolean DEFAULT false);
CREATE TABLE batch_stage (id bigserial PRIMARY KEY, batch_id bigint NOT NULL REFERENCES production_batch, stage text, started_at timestamptz, ended_at timestamptz,
                   machine_id int, operator_id int REFERENCES app_user, input_kg numeric, output_kg numeric, exception text);
CREATE TABLE downtime (id bigserial PRIMARY KEY, line_id int REFERENCES location, started_at timestamptz, ended_at timestamptz, reason_id int REFERENCES reason_code, batch_id bigint REFERENCES production_batch);
CREATE TABLE batch_cost (batch_id bigint PRIMARY KEY REFERENCES production_batch, material numeric, packaging numeric, labour numeric, power numeric, freight numeric, overhead numeric);

-- =========================================================
-- 8. SALES AND DISPATCH
-- =========================================================
CREATE TABLE sales_order (id bigserial PRIMARY KEY, doc_no text UNIQUE NOT NULL, customer_id int NOT NULL REFERENCES party, customer_po text, order_date date,
                   status text DEFAULT 'draft' CHECK (status IN ('draft','credit_hold','open','partial','closed','cancelled')));
CREATE TABLE sales_order_line (id bigserial PRIMARY KEY, so_id bigint NOT NULL REFERENCES sales_order, item_id int NOT NULL REFERENCES item, qty_kg numeric NOT NULL, rate numeric NOT NULL, dispatched_kg numeric DEFAULT 0);
CREATE TABLE dispatch (id bigserial PRIMARY KEY, doc_no text UNIQUE NOT NULL, so_id bigint NOT NULL REFERENCES sales_order, gate_pass_id bigint REFERENCES gate_pass,
                   weighment_id bigint REFERENCES weighment, status text DEFAULT 'planned' CHECK (status IN ('planned','loading','confirmed','delivered','returned')),
                   invoice_no text, eway_ref text, freight_amount numeric);
-- Each dispatch line names the exact finished lot. This is the forward-trace link.
CREATE TABLE dispatch_line (id bigserial PRIMARY KEY, dispatch_id bigint NOT NULL REFERENCES dispatch, lot_id bigint NOT NULL REFERENCES lot, bags int NOT NULL, qty_kg numeric NOT NULL);
CREATE TABLE sales_return (id bigserial PRIMARY KEY, dispatch_id bigint REFERENCES dispatch, lot_id bigint REFERENCES lot, qty_kg numeric, reason_id int REFERENCES reason_code, decision text, credit_note_no text);

-- Hard rule: only QC-released lots can appear in dispatch_line.
CREATE FUNCTION erp.check_dispatch_lot() RETURNS trigger AS $$
BEGIN
  IF (SELECT qc_status FROM erp.lot WHERE id = NEW.lot_id) <> 'released' THEN
    RAISE EXCEPTION 'Lot % is not QC-released', NEW.lot_id; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
CREATE TRIGGER trg_dispatch_lot BEFORE INSERT OR UPDATE ON dispatch_line FOR EACH ROW EXECUTE FUNCTION erp.check_dispatch_lot();

-- Same rule for production issue.
CREATE FUNCTION erp.check_issue_lot() RETURNS trigger AS $$
BEGIN
  IF (SELECT qc_status FROM erp.lot WHERE id = NEW.lot_id) <> 'released' AND NOT NEW.approved_deviation THEN
    RAISE EXCEPTION 'Lot % is not QC-released', NEW.lot_id; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
CREATE TRIGGER trg_issue_lot BEFORE INSERT OR UPDATE ON batch_consumption FOR EACH ROW EXECUTE FUNCTION erp.check_issue_lot();

-- =========================================================
-- 9. MAINTENANCE
-- =========================================================
CREATE TABLE asset (id serial PRIMARY KEY, asset_no text UNIQUE, name text, line_id int REFERENCES location, active boolean DEFAULT true);
CREATE TABLE maintenance_order (id bigserial PRIMARY KEY, asset_id int REFERENCES asset, kind text CHECK (kind IN ('preventive','breakdown')),
                   opened_at timestamptz, closed_at timestamptz, reason_id int REFERENCES reason_code, technician_id int REFERENCES app_user, action text, status text DEFAULT 'open');
CREATE TABLE maintenance_spare_use (id bigserial PRIMARY KEY, order_id bigint REFERENCES maintenance_order, item_id int REFERENCES item, qty numeric);

-- =========================================================
-- 10. FINANCE AND TALLY INTEGRATION
-- =========================================================
CREATE TABLE expense (id bigserial PRIMARY KEY, expense_date date, head text, amount numeric NOT NULL, cost_centre_id int REFERENCES cost_centre, doc_ref text, status text DEFAULT 'draft');
CREATE TABLE tally_outbox (id bigserial PRIMARY KEY, erp_doc_type text NOT NULL, erp_doc_id bigint NOT NULL, voucher_type text NOT NULL, payload_xml text NOT NULL,
                   status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','posted','failed','reversed')),
                   tally_company text, tally_voucher_ref text, error text, attempts int DEFAULT 0, queued_at timestamptz DEFAULT now(), posted_at timestamptz,
                   UNIQUE (erp_doc_type, erp_doc_id, voucher_type));       -- duplicate prevention
CREATE TABLE tally_inbound (id bigserial PRIMARY KEY, kind text CHECK (kind IN ('receipt','payment','balance','aging')), party_id int REFERENCES party,
                   invoice_ref text, amount numeric, as_of timestamptz, raw jsonb);
CREATE TABLE period_lock (fin_year text PRIMARY KEY, locked_until date NOT NULL);

-- =========================================================
-- TRACEABILITY QUERIES
-- =========================================================
-- Trace back: finished batch -> supplier lots -> suppliers
--   SELECT b.batch_no, l.lot_no, p.name AS supplier, l.received_on, c.qty_kg
--   FROM production_batch b JOIN batch_consumption c ON c.batch_id=b.id JOIN lot l ON l.id=c.lot_id LEFT JOIN party p ON p.id=l.supplier_id
--   WHERE b.batch_no = 'BAT-0001';
-- Trace forward: supplier lot -> batches -> customers
--   SELECT l.lot_no, b.batch_no, cu.name AS customer, d.doc_no, dl.qty_kg
--   FROM lot l JOIN batch_consumption c ON c.lot_id=l.id JOIN production_batch b ON b.id=c.batch_id
--   JOIN dispatch_line dl ON dl.lot_id=b.output_lot_id JOIN dispatch d ON d.id=dl.dispatch_id
--   JOIN sales_order so ON so.id=d.so_id JOIN party cu ON cu.id=so.customer_id
--   WHERE l.lot_no = 'LOT-0001';
-- Recall: hold everything touched
--   UPDATE lot SET qc_status='held' WHERE id IN (<output lots of affected batches>);
