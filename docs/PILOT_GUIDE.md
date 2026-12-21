# Taheri ERP: Pilot Guide and Staff Quick Reference

Written for: Taheri management and the plant team running the first pilot.

## 1. Pilot scope (recommended)

Run the system **alongside** the current paper/Excel process for 2 to 4 weeks at Baramati. Do not switch off the old process until the checks in section 5 are met.

Start with the **inbound and quality loop**, then add production and dispatch once it is stable:

| Week | Include | Roles involved |
|---|---|---|
| 1 | Gate and weighbridge, GRN, QC release, stock | Security, Stores, QC |
| 2 | Production batches, finished-batch release | Production, QC |
| 3 | Sales orders, dispatch, invoices, traceability | Sales, Dispatch, Finance |
| 4 | Credit control, receipts, claims, bills, reports | Finance, Purchase, Management |

## 2. Before day 1: data to load (in `/admin/` unless stated)

- [ ] **Company settings** (Cost settings): company name, address, GSTIN, GST state code, conversion cost per kg, bag cost, maximum discount %.
- [ ] **Locations**: quarantine area, raw material store, production line, finished goods store.
- [ ] **Items**: every raw material, bag, and finished product with HSN, **GST %** (confirm with the accountant), bag weight, standard cost, list price.
- [ ] **Suppliers**: tick *Approved* only after onboarding checks. Customers: GSTIN, address, **GST state code**, credit limit.
- [ ] **QC specifications**: replace the placeholder limits with Taheri's approved limits for each raw material and finished product.
- [ ] **Recipes**: enter lines (must total 100%), then approve. Set expected loss % and tolerance from real history.
- [ ] **Users**: one login per person, each in the right role group. Do not share logins. Remove the demo users.
- [ ] **Opening stock**: record opening stock as lots (ask your developer to import it; do not type it as receipts).
- [ ] **Tally**: confirm ledger names (sales, purchase, tax ledgers, party ledgers) before turning on the connector agent. Run the agent against a **test company** first.
- [ ] **Devices**: a tablet or PC at the gate/weighbridge, QC lab, packing and dispatch, each with reliable internet.

## 3. A day in the system: who does what

| Role | Screen (menu) | What to do | Cannot do |
|---|---|---|---|
| **Security** | Gate and weighbridge | Enter vehicle, supplier, material, gross and tare. The slip, GRN and a quarantine lot are created | Edit a saved weight |
| **Stores** | Lots, Stock, Stock counts, Rejected material | Check lots, count stock, return or dispose of rejected material | Release a lot |
| **QC** | QC queue | Enter test results. Release only if every parameter passes. Hold or reject with a reason. Decide on customer returns. Run recall | Release a failing lot |
| **Production** | Orders, New batch | Create a production order, then a batch: choose **released** lots and kg used, enter output and rejects | Use an unreleased lot |
| **Sales** | Quotations, Sales orders, Customer returns | Quote, convert, order, register returns | Dispatch, release credit holds |
| **Dispatch** | Dispatch | Pick released finished lots, enter bags and truck weights. Print the invoice | Dispatch if weights do not match bags |
| **Purchase** | Purchase orders, Claims, Bill verification | Raise POs, claims, enter supplier bills | Approve own PO or decide a mismatch it entered |
| **Finance** | Credit control, Receipts, Costing, Expenses, Tally sync | Approve POs, release credit holds, record receipts, issue credit notes, decide bill mismatches | |
| **Maintenance** | Maintenance | Log and close breakdowns, complete preventive tasks | |
| **Management** | Everything, Audit trail, Reports | Approve discounts, approve stock counts | |

## 4. Rules the system enforces (so staff know why a screen says no)

1. Material is in **quarantine** until QC releases it. Production cannot use it.
2. A lot that fails any limit **cannot be released**. It can be held or rejected.
3. Finished feed cannot be sold until QC releases that batch.
4. **Weighbridge net must equal bags x 40 kg** at dispatch (or the dispatch stops).
5. An order that would exceed the customer's credit limit is held until Finance releases it with a reason.
6. The person who creates a PO, a discounted quote, a stock count or a mismatched bill **cannot be the one who approves it**.
7. Customer returns go back to stock only if QC says restock.
8. Nothing is deleted. Stock changes are added entries; every change is in the **Audit trail**.

## 5. Pilot success checks (go-live criteria)

Run these every week and sign off:

- [ ] Physical stock count of 5 lots matches system stock within the agreed tolerance.
- [ ] Every vehicle weighed in the week appears as a GRN with the paper slip's weight.
- [ ] 5 finished batches traced back to suppliers and forward to customers, matching paper records.
- [ ] Batch yield and loss figures look plausible to the production head; variance flags are explained.
- [ ] Invoices produced by the system match what the accountant would issue (GST, HSN, totals).
- [ ] Tally test company shows the same sales and purchase totals as the ERP for the week.
- [ ] No staff member is working around the system (for example writing weights on paper and entering them later).

## 6. Known limits during the pilot

- E-invoice (IRN) and e-way bill are **not** generated by the system; continue the current process.
- The Tally agent has not been tested against Taheri's Tally; treat it as a test until validated.
- Weighbridge readings are typed in; there is no device link, labels or barcode scanning yet.
- The seed QC limits, recipes, costs and demo prices are placeholders.
- Hosting on Vercel is fine for a pilot. For daily plant use, move to a server with backups (see `ARCHITECTURE_AND_PLAN.md`).

## 7. If something goes wrong

- Wrong weight or wrong entry: do **not** delete. Ask a manager; corrections are recorded as adjustments with a reason.
- A screen refuses an action: read the red message; it states the rule. If the rule seems wrong for the real process, note it for the weekly review. Do not look for a workaround.
- Site error page: note the time and what you were doing; the developer can find it in the logs.
