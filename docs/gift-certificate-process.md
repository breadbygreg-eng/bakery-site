# Aiara Bakery — Gift Certificate Process Guide (SOP)

This guide covers the complete lifecycle for Aiara Bakery physical gift certificates: **selling & issuing**, **processing & tracking**, **redeeming (online & manual)**, **edge cases**, and **weekly reset / accounting**.

---

## Quick System Overview

All gift certificate data lives in two **persistent tabs** inside **Aiara Bakery Orders** (never cleared or reset weekly):

| Tab | Role | Edit Manually? |
|---|---|---|
| **`Gift Cards`** | Master registry (`AB-001`, `AB-002`, ...). Tracks issue date, purchaser/recipient, payment status, initial value, and live remaining balance. | Columns `A:G`, `J`, `M` only. **Never type in `H`, `I`, `K`, or `L`**—they auto-calculate from Row-1 formulas. |
| **`Gift Card Log`** | Append-only audit ledger of every redemption, split payment, and refund/reversal. | Normally updated automatically by the website or **🍞 Bakery Tools**. Never delete rows here. |
| **`Orders`** | Weekly bake fulfillment. Columns `J` (`Payment Status`), `K` (`Payment Method`), and `L` (`Gift Card Ref`) record gift card usage without affecting `Menu`, `Pack List`, or `Bake Tally`. | Managed automatically; safe to archive/clear weekly. |

---

## 1. Selling & Issuing Gift Certificates

### Option A: Single Certificate (Standard Sale)
1. Collect payment via **Venmo (`@aiarabakery`)**, **Zelle (`breadbygreg@gmail.com`)**, or **Cash**—or issue as **`Pending Payment`** if they haven't sent payment yet.
2. In **Aiara Bakery Orders**, click **🍞 Bakery Tools → 🎁 Gift Cards → Issue New Gift Card**.
3. Follow the 5 quick prompts:
   - **Purchaser name** (optional if walk-up/anonymous)
   - **Purchaser email or phone** (optional)
   - **Recipient name** (optional—leave blank if unknown)
   - **Initial dollar value** (e.g., `25`, `50`)
   - **Purchase payment status**: `Paid (Venmo)`, `Paid (Zelle)`, `Paid (Cash)`, `Pending Payment`, or `Comp`
4. The script auto-assigns the next sequential serial number (e.g., `AB-011`) and writes columns `A:G`. Columns `H:L` immediately calculate `Remaining Balance` and `Status`.
5. **Write the exact Serial ID (`AB-XXX`) on the physical certificate** before handing or mailing it out.

> **Pending Payment Auto-Activation:** If you hand out or mail a certificate before Venmo/Zelle arrives, set Column `F` (`Purchase Payment`) to **`Pending Payment`**. The card's `Status` stays `Pending Payment` (blocking redemption until paid). When the purchaser's Venmo/Zelle payment arrives for the exact initial value (or includes `AB-XXX` in the memo), `PaymentWatcher.gs` automatically flips Column `F` to `Paid (Venmo)` or `Paid (Zelle)`, making the card **`Active`**.

### Option B: Bulk Batch Issuance (e.g., 10 × $25 Cards, Unknown Recipients)
1. On the **`Gift Cards`** tab, enter the sequential serials in Column `A` (`AB-001` through `AB-010`), `Issue Date` in `B`, `Purchaser Name`/`Contact` in `C:D` (if known—leave blank if unknown), leave `Recipient Name` (`E`) blank, select the `Purchase Payment` dropdown in `F`, enter `25` in `G`, and add an optional note in `M`.
2. **Leave columns `H`, `I`, `J`, `K`, and `L` blank**—they automatically populate `$0.00`, `$25.00`, and `Active`.
3. When each recipient eventually uses their card online or at pickup, **`Gift Card Log`** automatically captures their real name and email on the redemption row (and you can optionally copy their name into `Gift Cards!E` if you'd like).

> **Note on Blank Purchaser/Recipient:** When `Purchaser` and `Recipient` are blank on a batch, anyone holding the physical serial code can redeem it online at `aiarabakery.com` and check its balance at `aiarabakery.com/gift-card`. If you fill in `Purchaser Name` on a bulk batch, recipients will need either the purchaser's name or their own name (once added to Col `E`) to use the `/gift-card` balance checker.

---

## 2. Processing & Tracking (Day-to-Day Operations)

### Status Definitions (Auto-Calculated in Column `K`)
- **`Active`** *(Green)* — Paid and unused (`Remaining Balance = Initial Value`). Ready to redeem.
- **`Partially Redeemed`** *(Yellow)* — Used on one or more orders, with remaining credit > $0.00.
- **`Redeemed`** *(Gray)* — Balance has reached $0.00. Cannot be used again.
- **`Pending Payment`** *(Blue)* — Issued, waiting on purchaser's payment. Blocked from redemption until paid.
- **`Void` / `Expired`** *(Red)* — Manually disabled via Column `J` (`Manual Override`). Blocked from redemption.

### Checking a Customer's Remaining Balance
- **For Greg (in Sheets):** Open the **`Gift Cards`** tab or click **🍞 Bakery Tools → 🎁 Gift Cards → Check Gift Card Balance** and enter `AB-XXX`.
- **For Customers (self-serve):**
  - Every order confirmation page and receipt email prints their updated remaining balance automatically.
  - They can also check anytime (even when the store is closed) at **`https://aiarabakery.com/gift-card`**.

---

## 3. Redeeming Gift Certificates

### Flow A: Online Redemption (Customer enters `AB-XXX` at `aiarabakery.com`)
Everything happens automatically when the customer submits their weekly bread order:
1. Customer enters their code (e.g., `AB-001` or `ab-1`—auto-normalized) in the optional **Gift Certificate Code** box on the checkout form.
2. The server verifies the card on **`Gift Cards`** (must be `Active` or `Partially Redeemed` with balance > $0) and recalculates the order total against **`Menu`** prices.
3. **Full Coverage** *(Example: $11.00 loaf paid with $25.00 card `AB-001`)*:
   - Appends an `$11.00` `Redemption` row to **`Gift Card Log`** (`Balance After = $14.00`).
   - Writes to **`Orders`**:
     - `Order Total` (`I`): `$11.00`
     - `Payment Status` (`J`): `Paid (GC AB-001)`
     - `Payment Method` (`K`): `Gift Certificate`
     - `Gift Card Ref` (`L`): `AB-001 (-$11.00)`
   - **Customer receipt & email:** Hides the Venmo/Zelle box and displays **"Paid in Full with Gift Certificate AB-001 — Remaining Balance: $14.00"**.
   - **Payment Watcher:** Sees `Paid (GC AB-001)` and skips it—zero false "unpaid" alerts.
4. **Partial / Split Payment** *(Example: $15.00 loaf paid with $11.00 remaining on `AB-001`)*:
   - Applies the remaining `$11.00` to **`Gift Card Log`** (`Balance After = $0.00`, card flips to `Redeemed`).
   - Writes to **`Orders`**:
     - `Order Total` (`I`): `$15.00` *(full retail value preserved for sales reporting)*
     - `Payment Status` (`J`): `GC AB-001 -$11.00 (Pending $4.00)`
     - `Payment Method` (`K`): `Gift Certificate + Venmo/Zelle`
     - `Gift Card Ref` (`L`): `AB-001 (-$11.00)`
   - **Customer receipt & email:** Shows the itemized deduction and prompts Venmo/Zelle for **only $4.00**.
   - **Payment Watcher:** Matches the incoming `$4.00` Venmo/Zelle transfer (without confusing it for a VIP `$4` upgrade) and updates `Orders!J` to **`Paid (GC AB-001 + Venmo)`** (or `+ Zelle`).
5. **Invalid / Empty / Void Code:**
   - Never blocks the customer from reserving their bread before the 8:00 PM cutoff.
   - Records the order as normal `Pending`, notes the reason in `Orders!H`, and tells the customer on the confirmation page & email that full payment is due via Venmo/Zelle.

### Flow B: Manual / In-Person Redemption (Pickup, Email, or VIP Add-on)
Use this when a customer hands you a physical certificate at pickup, puts the code in Notes, uses two cards on one order, or applies a gift card to a VIP add-on/extra loaf:
1. Click the customer's row on the **`Orders`** tab.
2. Click **🍞 Bakery Tools → 🎁 Gift Cards → Redeem Gift Card on Selected Order**.
3. Type the serial ID (e.g., `AB-001`) and press OK.
4. The script automatically logs the redemption in **`Gift Card Log`**, deducts up to the remaining balance, and updates `Orders!J:L`. *(If paying with two cards, simply run this twice on the same row—each card gets its own log row.)*

### Flow C: Using a Gift Card Toward Monthly VIP Dues ($30)
1. Append a row to **`Gift Card Log`** with `Action = VIP Dues`, the `Serial ID`, customer name/email, and `Amount Applied` (e.g., `25.00` or `30.00`).
2. Update **`Bread Subscriptions!D`** (`Last Date Paid`) once the full `$30.00` is covered (if partial, collect the remaining `$5.00` via Venmo/Zelle).

---

## 4. Cancellations, Refunds & Voiding

- **Order Canceled / Loaf Sold Out (Restore Card Balance):**
  - **Never delete rows** from **`Gift Card Log`**.
  - Click **🍞 Bakery Tools → 🎁 Gift Cards → Reverse / Refund Redemption**, enter the Serial ID, dollar amount to restore (e.g., `11.00`), and reason.
  - This appends a negative `Reversal` row (`-11.00`) to `Gift Card Log`. `Remaining Balance` and `Status` automatically revert with a complete audit trail.
- **Lost, Damaged, or Voided Certificate:**
  - Click **🍞 Bakery Tools → 🎁 Gift Cards → Void Gift Card** (or select `Void` in `Gift Cards` Column `J`).
  - If replacing a lost card, void the old serial, issue a new serial for the exact remaining balance, and note `"Replacement for AB-XXX"` in Column `M`.

---

## 5. Weekly Bake Reset & Bookkeeping

### Weekly Order Reset / Archiving
- Update `Settings!B4` (`Current Bake Start`) and `Settings!B5` (`Next Bake Date`)—or archive/delete old rows from **`Orders`**—exactly as usual.
- **`Gift Cards`** and **`Gift Card Log`** have zero formulas pointing to **`Orders`**, so balances and history stay 100% intact across resets.

### Bookkeeping (Avoid Double-Counting Revenue)
- **When you sell a certificate (e.g., 10 × $25 = $250):** Cash collected is **Gift Card Liability (Deferred Revenue)**—not bread revenue yet.
- **When a customer redeems a certificate for bread:** Revenue is recognized in **`Orders!I`** (`Order Total`) for that bake week.
- **Check Outstanding Liability Anytime:** Use this formula in any summary cell:
  ```excel
  =SUMIFS('Gift Cards'!I2:I, 'Gift Cards'!K2:K, "Active") + SUMIFS('Gift Cards'!I2:I, 'Gift Cards'!K2:K, "Partially Redeemed")
  ```

---

## One-Time Apps Script Setup Checklist
1. Open **Aiara Bakery Orders → Extensions → Apps Script**.
2. Replace `PaymentWatcher.gs` with `scripts/payment_watcher.gs`.
3. Create `GiftCards.gs` and paste `scripts/gift_cards.gs`.
4. Add the `🎁 Gift Cards` submenu block right before `.addToUi();` inside `onOpen()`, click **Save**, and reload the spreadsheet.
