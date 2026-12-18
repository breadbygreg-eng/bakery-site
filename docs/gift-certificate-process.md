# Aiara Bakery — Gift Certificate Process Guide & Flowchart (v2)

This updated SOP covers every part of the Aiara Bakery gift certificate lifecycle—including **live online purchasing**, **Cloudflare Turnstile bot protection**, **`AB-011-XXXX` security suffixes**, **first-use recipient auto-registration**, **redeeming**, **refunds/voids**, and **bookkeeping**.

---

## End-to-End Process Chart

```mermaid
flowchart TD
    subgraph ISSUANCE["1. Selling & Issuing"]
        A1["Customer buys online at aiarabakery.com/gift-card\n(Turnstile protected, Recipient Name optional,\nworks even when Store Status = Closed)"]
        A2["Greg issues manually via\nBakery Tools -> Gift Cards -> Issue New Gift Card\nor bulk batch in Gift Cards tab"]
        A1 --> B1["Server generates AB-011-XXXX (4-char security suffix)\nWrites A:G + M to Gift Cards as Pending Payment\nEmails Purchaser + BCC Greg"]
        A2 --> B2["Generates AB-011-XXXX\nWrites A:G to Gift Cards\n(Paid or Pending Payment)"]
    end

    subgraph ACTIVATION["2. Payment & Auto-Activation"]
        B1 --> C1["Purchaser sends Venmo/Zelle\n(single card OR batch total, e.g. 2 x $25 = $50)"]
        C1 --> C2["PaymentWatcher.gs matches payer / memo\nFlips Gift Cards!F -> Paid (Venmo/Zelle)"]
        C2 --> D["Gift Cards!K Status auto-flips to ACTIVE"]
        B2 -->|Paid| D
        B2 -->|Pending Payment| C1
    end

    subgraph BALANCE["3. Balance Check Anytime"]
        D -.-> E1["Customer visits aiarabakery.com/gift-card?tab=balance\nEnters Code + Cloudflare Turnstile\n(No giver name required; zero PII exposed)"]
        D -.-> E2["Greg runs Bakery Tools -> Check Gift Card Balance"]
    end

    subgraph REDEMPTION["4. Redeeming & First-Use Auto-Registration"]
        D --> F1["Online: Customer enters code on aiarabakery.com checkout"]
        D --> F2["Manual: Greg selects Orders row ->\nBakery Tools -> Redeem Gift Card on Selected Order"]
        F1 --> G["Auto-Register Recipient:\nIf Gift Cards!E is blank, fills in redeemer's name!"]
        F2 --> G
        G --> H["Appends immutable row to Gift Card Log\nBYROW formulas auto-update Gift Cards H, I, K, L"]
        H --> I{"Order Covered\nin Full?"}
        I -->|Yes| J1["Orders!J = Paid (GC AB-011-XXXX)\nVenmo/Zelle hidden on receipt\nPayment Watcher ignores order"]
        I -->|Partial / Split| J2["Orders!J = GC AB-011-XXXX -$X (Pending $Y)\nReceipt prompts Venmo/Zelle for $Y only"]
        J2 --> J3["PaymentWatcher.gs clears $Y Venmo/Zelle ->\nOrders!J = Paid (GC AB-011-XXXX + Venmo/Zelle)"]
    end
```

---

## What Changed in v2 (Quick Summary)

| Area | What's New |
|---|---|
| **Serial Number Format** | `AB-001`–`AB-010` stay valid as legacy codes. Starting at **`AB-011`**, every new card automatically gets a 4-character handwritten-friendly security suffix (no `0/O/1/I/L`), e.g. **`AB-011-7K4M`**. |
| **Live Online Purchasing** | Customers can buy 1–10 certificates ($10–$500 each) anytime via the **"Buy Gift Card"** button on `/` or at **`aiarabakery.com/gift-card`**—without touching `Orders`, `Menu` inventory, `Pack List`, or `Bake Tally`. |
| **Unknown Recipients** | `Recipient Name` is **optional** at purchase. The first time the recipient uses the card (online or manually), their name is **automatically registered** into `Gift Cards!E`! |
| **Balance Checker (`/gift-card`)** | **No purchaser/recipient name required** anymore. Protected by **Cloudflare Turnstile** (with an automatic built-in math human check active until you paste your Cloudflare keys into Vercel). Returns only `Status` and `Remaining Balance` (never PII). |
| **Batch Auto-Activation** | If someone buys multiple cards online (e.g., `2 × $25 = $50`) and sends one `$50` Venmo/Zelle payment, `PaymentWatcher.gs` automatically activates **all** of their pending cards at once. |

---

## 1. Selling & Issuing Gift Certificates

### Option A: Online Customer Purchase (`aiarabakery.com/gift-card`)
1. Customer clicks **"Buy Gift Card"** on your homepage (works even when `Store Status` is `Closed` between bakes).
2. They choose amount (`$25`, `$50`, `$75`, `$100`, or custom `$10`–`$500`), quantity (`1`–`10`), their name & email, handoff/delivery preference (WWS / Clarksburg / DC / Woodmont / Mail / Digital code), and optional `Recipient Name`.
3. The site reserves sequential suffixed serial(s) (`AB-011-7K4M`, ...) directly in **`Gift Cards`** as **`Pending Payment`** (cannot be redeemed until paid) and emails the purchaser (BCC'ing `greg@aiarabakery.com`) with Venmo/Zelle instructions.
4. When Venmo/Zelle lands, **`PaymentWatcher.gs`** automatically flips Column `F` to `Paid (Venmo)` / `Paid (Zelle)` and the card becomes **`Active`**.
5. Write the reserved serial code(s) on your physical certificate(s) and deliver/mail per their chosen handoff option.

### Option B: Manual Issuance (Walk-Up / Direct Sale)
1. In **Aiara Bakery Orders**, click **🍞 Bakery Tools → 🎁 Gift Cards → Issue New Gift Card**.
2. Enter Purchaser, Contact, Recipient *(leave blank if unknown)*, Dollar Value, and Payment Status (`Paid (Venmo)`, `Paid (Zelle)`, `Paid (Cash)`, `Pending Payment`, or `Comp`).
3. The script assigns the next `AB-NNN-XXXX` code and writes `A:G`. Write that exact code on the physical certificate.

### Option C: Bulk Batch Issuance (e.g., 10 × $25 Cards)
1. Either run **Issue New Gift Card** or enter sequential codes in `Gift Cards` (`A:G` + `M`, leaving `H`, `I`, `K`, `L` blank so Row-1 `BYROW` formulas auto-calculate).
2. Leave `Recipient Name` (`E`) blank—each card will auto-register to its recipient the first time they use it.

---

## 2. Redeeming & First-Use Auto-Registration

### Online Redemption (Customer enters code at `aiarabakery.com`)
- Customer types their code (`AB-001` or `AB-011-7K4M`, case-insensitive) into the optional **Gift Certificate Code** field at checkout.
- **First-use auto-registration:** If `Gift Cards!E` (`Recipient Name`) is blank, the site automatically writes the customer's name there!
- **Full Coverage (`Order Total <= Remaining Balance`):**
  - Appends a `Redemption` row to **`Gift Card Log`**.
  - Writes `Orders!J = Paid (GC AB-011-7K4M)`, `Orders!K = Gift Certificate`, `Orders!L = AB-011-7K4M (-$11.00)`.
  - Confirmation page & email hide Venmo/Zelle and show remaining balance.
- **Split Payment (`Order Total > Remaining Balance`):**
  - Uses the entire remaining balance (card flips to `Redeemed`).
  - Keeps `Orders!I` at the full gross order total and sets `Orders!J = GC AB-011-7K4M -$11.00 (Pending $4.00)`.
  - Confirmation page & email request **only** the remainder (`$4.00`).
  - When that Venmo/Zelle arrives, **`PaymentWatcher.gs`** marks `Orders!J` as **`Paid (GC AB-011-7K4M + Venmo)`** (even if the remainder is `$4.00`—never confused with a VIP `$4` upgrade).
- **Invalid / Pending / Empty Code:** Order still goes through as normal `Pending` (so customers never miss the 8:00 PM cutoff), with a friendly note on receipt + email that full payment is due via Venmo/Zelle.

### Manual Redemption (Pickup, Two Cards, or VIP Add-ons)
1. Click the order row on **`Orders`**.
2. Click **🍞 Bakery Tools → 🎁 Gift Cards → Redeem Gift Card on Selected Order**.
3. Enter the code (`AB-001` or `AB-011-7K4M`). Recipient auto-registers if blank, **`Gift Card Log`** updates, and `Orders!J:L` updates cleanly.

### Cancellations, Refunds & Voiding
- **Order Canceled / Refund to Card:** Never delete rows from **`Gift Card Log`**. Click **🍞 Bakery Tools → 🎁 Gift Cards → Reverse / Refund Redemption** to append a negative `Reversal` row—balance and status automatically restore with a complete audit trail.
- **Void / Replace Lost Card:** Click **🍞 Bakery Tools → 🎁 Gift Cards → Void Gift Card** (sets `Manual Override = Void` in Col `J`). To replace, issue a new card for the remaining balance and note `"Replacement for AB-XXX"` in Col `M`.

---

## 3. Weekly Reset & Accounting

- **Weekly Bake Reset:** Update `Settings!B4` / `Settings!B5` or archive old `Orders` rows as usual. Neither **`Gift Cards`** nor **`Gift Card Log`** depends on `Orders`, so balances and history are 100% preserved.
- **Deferred Revenue vs. Bread Sales:** Money collected when selling a certificate (`Gift Cards!G`) is **Gift Card Liability**; earned bread revenue is recorded in **`Orders!I`** when loaves are baked. Check total open liability anytime with:
  ```excel
  =SUMIFS('Gift Cards'!I2:I, 'Gift Cards'!K2:K, "Active") + SUMIFS('Gift Cards'!I2:I, 'Gift Cards'!K2:K, "Partially Redeemed")
  ```

---

## 4. Setup Checklist (Update Your Files + Turnstile Keys)

### A. Update Your Two Apps Script Files in `Aiara Bakery Orders`
Open **Aiara Bakery Orders → Extensions → Apps Script**:
1. **`PaymentWatcher.gs`** — Replace with the latest `scripts/payment_watcher.gs` *(adds `AB-011-XXXX` memo matching + multi-card batch purchase activation + Drew Sample alias + GC split-payment handling)*.
2. **`GiftCards.gs`** — Create/replace with the latest `scripts/gift_cards.gs` *(generates `AB-011-XXXX` suffixes + auto-registers blank recipients on manual redemption)*.
3. **`Code.gs` (`onOpen()`)** — Make sure the `🎁 Gift Cards` submenu block is right before `.addToUi();`, then click **Save** and reload the sheet.

### B. Turn On Cloudflare Turnstile in Vercel (2 Minutes, Free)
*(Right now the site automatically uses its built-in signed human math check so you're already protected—Turnstile switches on automatically the instant you add these two keys!)*
1. Log into `https://dash.cloudflare.com` → **Turnstile** → **Add Widget**.
2. Name: `Aiara Bakery`, Hostnames: `aiarabakery.com` and `www.aiarabakery.com`, Widget Mode: **Managed** (recommended).
3. Copy the **Site Key** and **Secret Key**.
4. In **Vercel → Your `bakery-site` Project → Settings → Environment Variables**, add:
   - `TURNSTILE_SITE_KEY` = *(your Site Key)*
   - `TURNSTILE_SECRET_KEY` = *(your Secret Key)*
5. Trigger a quick redeploy in Vercel—Cloudflare Turnstile will automatically replace the fallback check on both **Buy a Gift Certificate** and **Check Balance**!
