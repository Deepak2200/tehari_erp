# Taheri ERP: 10-Minute Management Demo

Written for: Taheri's directors and department heads, presented by the project lead.

**The story in one sentence:** *a truck of Parle biscuit waste arrives, becomes ReNourish cattle feed, and ships to Hindustan Feeds. At every step the system stops mistakes, and afterwards it can show exactly where every kilo came from and went.*

Every input and result below is checked by an automated test (`DemoScriptTest`), so the numbers on screen will match this page on a fresh demo database.

## Set up (10 minutes, before the meeting)

1. Fresh database with the demo data (`seed_demo --password …`) so numbers start at LOT-00001, BAT-00001, INV-00001.
2. In Admin, set these **demo values** (real values come from Taheri's accountant and QC):
   - Item *ReNourish*: GST % = 5, HSN = 2309, List price per kg = 30
   - Customer *Hindustan Feeds*: GST state code = 27, Credit limit = 1000000
3. Open the site in a browser. You will switch users; keep a private window per role or sign out and in. Password for all demo users is the one you chose.

## The walkthrough

| # | Time | Sign in as | What you do | What to say | What the audience sees |
|---|---|---|---|---|---|
| 1 | 1 min | `security` | **Gate and weighbridge**: supplier *Parle Products*, material *Biscuit waste*, vehicle `MH42AB1204`, driver Ramesh, gross **18500**, tare **6200**, store in BRM/QUAR. Save | "The gate captures the truck and weights once. Nobody can edit a saved weight." | GRN-00001 and **LOT-00001 (12300 kg) in quarantine** |
| 2 | 2 min | `qc` | **QC queue**, open the lot. First enter moisture 11.5, sand 1.2, **aflatoxin 25**, choose *Release* | "Aflatoxin must be under 20 ppb. Watch what happens." | Red message: **Cannot release**. Lot stays in quarantine |
| | | | Now enter aflatoxin **12** and release | "QC cannot be overruled by production or sales." | Lot becomes **Released** |
| 3 | 2 min | `production` | **Orders**: create ReNourish, target 10000. **New batch**: pick that order, source lot LOT-00001 for **10000** kg, output **9600**, rejects 0 | "Only released material can be used. The system works out the loss and the bags." | **BAT-00001: 240 bags, yield 96.0%**, no variance flag. Output lot waits for QC |
| 4 | 1 min | `qc` | Release the finished lot: fat 8.4, protein 10.2, fibre 10, moisture 10.5, sand 1, aflatoxin 3 | "Finished feed is checked against the ReNourish specification before it can be sold." | Finished lot **Released** |
| 5 | 1 min | `sales` | **Sales orders**: Hindustan Feeds, ReNourish, 4000 kg at 25 | "The system checks credit before accepting." | SO-00001 open (not on hold) |
| 6 | 2 min | `dispatch` | **Dispatch**: that order, vehicle `MH12XY3456`, tare **7000**, gross **10500**, lot = finished lot, bags **100**. Confirm | "Truck weight must equal bags x 40 kg." | Red message: **weight differs from loaded**. Nothing is saved |
| | | | Change gross to **11000**, confirm. Open **Dispatch history** and click the invoice | "Now it matches. The GST invoice is produced." | **INV-00001**: taxable 100,000.00, CGST 2,500.00, SGST 2,500.00, **total 105,000.00** |
| 7 | 1 min | `qc` | **Traceability**: enter `BAT-00001` | "Suppose a customer reports a problem." | Source lot, supplier **Parle Products**, truck **MH42AB1204**, and customer **Hindustan Feeds** on one page |
| 8 | 1 min | `finance` | **Tally sync** then **Batch costing** | "The invoice is queued for Tally. Costs are worked out per batch." | INV-00001 *pending*. Batch cost: material 20,000, bags 1,440, conversion 33,600, **total 55,040 = 5.73 per kg** |

**Optional closing (1 min)**, as `qc`: **Recall**, choose BAT-00001, reason "Demo: suspected contamination". The batch is put on hold and the screen lists **1 shipment affected: Hindustan Feeds**. "In a real incident this takes seconds instead of days."

## Talking points for each audience

- **Directors:** one record from supplier truck to customer invoice; credit is controlled; every change is logged (show **Audit trail**).
- **QC head:** specifications are enforced by the system, not memory; nothing unreleased moves.
- **Production head:** yield and loss are calculated per batch; variance beyond tolerance is flagged.
- **Accounts:** GST split is automatic; amounts flow to Tally as vouchers; no double entry.
- **Plant staff:** screens work on a tablet; each person sees only their job.

## Honest answers to likely questions

| Question | Answer |
|---|---|
| Is this connected to our Tally today? | The connection is built but must be tested on Taheri's Tally with a test company before relying on it. |
| Are the specs and recipes real? | No. They are placeholders; Taheri's approved values are loaded during the pilot. |
| Is GST correct? | The mechanics are tested (CGST+SGST vs IGST, rounding). The **rates** are set by your accountant; none are preset. |
| E-invoice and e-way bill? | Not included yet; the current process continues. |
| Can it read our weighbridge automatically? | Not yet. Weights are typed; automatic reading needs the weighbridge model and a device interface. |
| What if the internet drops at the plant? | Today it needs a connection. Offline entry is a design option to decide in the pilot. |
| What happens to our data? | Nothing is ever deleted; corrections are recorded with a reason and a user. |
| How long to go live? | A 2 to 4 week pilot alongside the paper process (see `PILOT_GUIDE.md`), then step by step by area. |

## If something goes wrong during the demo

- A page shows an error: go back, and say "this screen refused an action on purpose; here is the rule". Most surprises are a rule working.
- You mistyped a number: continue; every step still works with different numbers, only the quoted results change.
- The site is slow on first load: it may be waking up (first request after idle); refresh once.
