# Taheri ERP: Architecture Proposal and Delivery Plan (Draft)

Status: discovery-stage proposal. Stack and durations are recommendations to be validated with the client and the delivery team. No pricing is included.

## 1. Architecture

```
 Browsers / tablets (PWA)                Windows PC at Mumbra or Baramati office
 ┌──────────────────────┐               ┌─────────────────────────────┐
 │ Web app (React/PWA)  │               │ Tally Connector Agent       │
 │ desktop + plant UIs  │               │  - polls ERP outbox (HTTPS) │
 └─────────┬────────────┘               │  - posts XML to TallyPrime  │
           │ HTTPS / JSON               │    on localhost:9000        │
 ┌─────────▼────────────┐   outbound    │  - pulls balances/receipts  │
 │ API server           │◄──────────────┤  - returns acks and errors  │
 │ (modular monolith)   │   only        └──────────────┬──────────────┘
 └─────────┬────────────┘                              │ XML over HTTP (local)
           │                                   ┌───────▼────────┐
 ┌─────────▼────────────┐                      │   TallyPrime   │
 │ PostgreSQL           │                      └────────────────┘
 │ (schema.sql)         │   Object storage: COA, weighment slips, QC attachments
 └──────────────────────┘   Job queue: alerts, sync retries, report exports
```

### Key decisions

| Area | Recommendation | Reason |
|---|---|---|
| Style | **Modular monolith**, one deployable, modules matching the 12 screen groups | One plant, small team; microservices add cost without benefit |
| Backend | TypeScript (NestJS) or Python (Django), the team's strength decides | Both suit forms-heavy business apps with strong ORMs and admin tooling |
| Database | PostgreSQL | Schema relies on constraints, triggers, generated columns and a ledger view |
| Frontend | React single-page app as a **PWA** | Tablet and mobile at gate, weighbridge, QC and loading without native apps |
| Hosting | Cloud VM in India region (or on-prem server at Baramati if internet is unreliable); decide in discovery | The scope document leaves hosting open |
| Tally link | **Outbound-only agent** next to Tally | Tally is usually on a desktop; the scope says never expose it to the internet |
| Auth | Username/password + OTP for finance and admin roles, role-based access | Matches the roles and restricted recipes/costs in the scope |
| Documents | PDF templates (GRN, weighment slip, challan, COA, gate pass) | Printed documents drive plant operations |

### Tally connector design

1. When a document reaches a postable state (approved purchase bill, confirmed dispatch invoice, approved expense), the API writes a row to `tally_outbox` in the same transaction.
2. The agent polls for `pending` rows over HTTPS, builds or receives the voucher XML, and posts it to TallyPrime.
3. It reports back the Tally voucher reference or the error. Rows become `posted` or `failed`.
4. The unique key on the outbox prevents duplicates. Failed rows appear on the sync error screen for authorised retry.
5. The agent also pulls receipts, ledger balances and aging into `tally_inbound` on a schedule.
6. **Open item:** decide whether Tally holds item-level stock or only summary entries. This changes which vouchers are posted (see the scope document, data ownership section).

### Offline and plant realities

- Gate and weighbridge screens should queue entries locally and sync when connectivity returns, if Baramati's internet is unreliable. Confirm in discovery before design sign-off, as the scope document says.
- Weighbridge starts as manual entry. A device adapter (serial/TCP) is a later add-on once make and model are known.
- Label printing and barcode/QR scanning are optional add-ons once devices are chosen.

### Non-functional baseline

- Daily database backups plus point-in-time recovery; restore tested before go-live.
- Audit log append-only. Posted periods locked from edits.
- Performance is not a concern at this volume (tens of vehicles a day); design for correctness first.

## 2. Delivery plan

Durations are indicative, for a small team of around 4 to 6 people, and will change with scope sign-off.

| Phase | Content | Screens | Indicative time | Exit check |
|---|---|---|---|---|
| 0. Discovery | Workshops at Baramati and Mumbra, process mapping, Tally review, recipe and QC spec collection, hardware survey, scope sign-off | 0 | 3 to 4 weeks | Signed scope; list of the open questions below resolved |
| 1. Foundation and inbound | Access/admin, masters, procurement, gate and weighbridge, GRN, inventory, incoming QC | about 50 | 8 to 10 weeks | A received lot flows from gate to QC release to stock with full audit |
| 2. Manufacturing and outbound | Recipes, production orders, batch execution, yield, packing, finished QC and COA, sales, dispatch, traceability and recall | about 40 | 8 to 10 weeks | A batch traces back to suppliers and forward to customers end to end |
| 3. Finance and Tally | Connector, voucher mapping, payables and receivables views, expenses, batch costing, reconciliation | about 13 | 5 to 7 weeks | Voucher postings reconcile with Tally for a test month |
| 4. Maintenance, MIS, sustainability | Asset and breakdown, dashboards, report centre, alert rules, sustainability report | about 10 | 3 to 4 weeks | Dashboards match source records |
| 5. Pilot and go-live | Data migration, UAT, training, parallel run, cutover reconciliation, hypercare | n/a | 4 to 6 weeks | Opening stock and balances reconciled; sign-off |

Phase 1 and 2 may be run partly in parallel by separate sub-teams once the lot and QC foundation is stable.

### Suggested pilot cut

If the client wants value early, go live first with **gate, weighbridge, GRN, QC and inventory** at Baramati (end of phase 1). It replaces paper and Excel at the entry point, which is where the traceability starts.

## 3. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Recipes and QC specs not documented | Phase 2 cannot be built | Collect in discovery; start with ReNourish and FatBoost only |
| Input material varies by supplier and day | Recipes are ranges, not fixed formulas | Model tolerances and approved alternatives; allow approved deviations |
| Tally version, usage or item-stock method unknown | Connector rework | Connectivity and voucher-mapping assessment in phase 0 |
| Plant users not used to software | Poor data entry | Tablet-first screens, minimal fields, training, supervisor-led rollout |
| Unreliable internet at Baramati | Gate and weighbridge stall | Offline queue or local server, decided in discovery |
| Scope creep (payroll, portals, CCTV, bots) | Delay | The scope document excludes these; handle as change requests |
| Statutory items (e-invoice, e-way bill) | Compliance gaps | Confirm with the client's accountant which APIs are in use |

## 4. Open questions to close in discovery

1. Does Taheri use Tally today? Which version, and does it hold item-level stock?
2. What are the real line capacities and shifts (the 150 MT/day figure is a brochure number)?
3. Which weighbridge make and model is installed, and are barcode/QR scanners wanted?
4. Are any supplier collections zero-cost or paid as a service?
5. What are the approved QC limits per product, including whether FatBoost has protein and fibre specs?
6. Hosting: cloud, or a server at Baramati? What is the internet quality at the plant?
7. Which entities are in scope? The brochure shows Burhani Alloys and Golden Soil Agro as group companies; the scope excludes multi-company unless agreed.
8. Is e-invoicing or e-way bill generation required inside the ERP or left to the current process?
