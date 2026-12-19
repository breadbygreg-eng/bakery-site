/**
 * Aiara Bakery — Automated Gmail (Venmo & Zelle) -> Google Sheets Payment Watcher
 *
 * Strictly READ-ONLY on Gmail (never modifies, labels, archives, or deletes emails).
 * Tracks every processed Gmail message ID in the "Payment Log" tab for idempotency.
 *
 * Setup (2 ways — works out of the box for both!):
 * ------------------------------------------------------------------------
 * Option A (Recommended — inside "Aiara Bakery Orders"):
 *   1. Route/forward Venmo & Zelle payment alerts to breadbygreg@gmail.com
 *      (this script handles BOTH direct and "Fwd:" forwarded emails!).
 *   2. In "Aiara Bakery Orders", open Extensions -> Apps Script.
 *   3. Create a new script file named PaymentWatcher.gs and paste this file.
 *   4. In your onOpen() "🍞 Bakery Tools" menu, optionally add:
 *        .addItem('Check Payments Now', 'checkPaymentsNow')
 *        .addItem('Preview Payments (Dry Run)', 'previewPaymentsDryRun')
 *   5. In Apps Script -> Triggers (clock icon) -> Add Trigger:
 *        - Function: watchPaymentEmails
 *        - Event source: Time-driven
 *        - Type: Minutes timer -> Every 15 minutes
 *
 * Option B (Standalone under geewillits@gmail.com or another Gmail):
 *   1. Open script.google.com under the Gmail account receiving Venmo/Zelle alerts.
 *   2. Paste this file, keep PAYMENT_SHEET_ID set below, and share
 *      "Aiara Bakery Orders" with that Gmail account as Editor.
 *   3. Add the same 15-minute Time-driven trigger for watchPaymentEmails.
 */

// --- CONFIGURATION ---
const PAYMENT_SHEET_ID = '1sOasnQCcHvHEoyGcnvSpnRrTA8LRm2KexCoCB-L55-8';
const PAYMENT_OWNER_EMAIL = 'greg@aiarabakery.com';
const PAYMENT_LOOKBACK_DAYS = 14;          // Search Gmail over the last N days
const VIP_MONTHLY_DUES_AMOUNT = 30.00;     // Flat monthly VIP Bread Club dues
const VIP_UPGRADE_AMOUNT = 4.00;           // Multi-grain VIP upgrade fee
const SYNC_BREVO_ON_VIP_PAYMENT = true;    // Calls /tasks/sync-lists when a VIP renews
const PAYMENT_SYNC_BASE_URL = 'https://aiarabakery.com';
const PAYMENT_CRON_SECRET = '';            // Optional: match CRON_SECRET in Vercel if set

const PAYMENT_LOG_SHEET_NAME = 'Payment Log';
const PAYMENT_ALIASES_SHEET_NAME = 'Payment Aliases';
const GIFT_CARDS_SHEET_NAME = 'Gift Cards';

// Built-in nickname/spouse aliases (you can also add rows in the "Payment Aliases" tab)
const DEFAULT_PAYMENT_ALIASES = {
  'dub': 'justin.a.willits@gmail.com',
  'jw': 'justin.a.willits@gmail.com',
  'jdub': 'justin.a.willits@gmail.com',
  'dubba': 'justin.a.willits@gmail.com',
  'jenni chaves': 'jchaves@washingtonwaldorf.org',
  'aryadne bryant': 'aryadne.bryant@gmail.com',
  'a bryant': 'aryadne.bryant@gmail.com',
  'andrew sample': 'dsample@washingtonwaldorf.org',
};

// Gmail search query (broad enough for direct + forwarded Venmo/Zelle alerts;
// strict parser below filters out outbound order receipts, marketing, and outgoing transfers)
function buildPaymentSearchQuery_(lookbackDays) {
  const days = lookbackDays || PAYMENT_LOOKBACK_DAYS;
  return (
    'newer_than:' + days + 'd (' +
      'from:venmo@venmo.com ' +
      'OR subject:"paid you" ' +
      'OR subject:"sent you" ' +
      'OR subject:"Zelle" ' +
      'OR "venmo@venmo.com" ' +
      'OR "received a Zelle" ' +
      'OR "sent you money with Zelle" ' +
      'OR "Zelle payment from"' +
    ') -from:greg@aiarabakery.com -subject:"Order Received" -subject:"Pre-Order Received"'
  );
}

// --- PUBLIC ENTRYPOINTS (TRIGGERS & MENU) ---

/**
 * Time-driven trigger entrypoint (e.g. every 15 minutes). Silent unless errors/review items occur.
 */
function watchPaymentEmails() {
  return runPaymentWatcher_({ dryRun: false, interactive: false });
}

/**
 * Menu button: Runs the payment watcher immediately and shows a summary alert.
 */
function checkPaymentsNow() {
  return runPaymentWatcher_({ dryRun: false, interactive: true });
}

/**
 * Menu button: Dry-run preview — parses & matches emails without modifying any cells.
 */
function previewPaymentsDryRun() {
  return runPaymentWatcher_({ dryRun: true, interactive: true });
}

// --- CORE ORCHESTRATOR ---

function _openOrdersSpreadsheet_() {
  try {
    const active = SpreadsheetApp.getActiveSpreadsheet();
    if (active) return active;
  } catch (e) {
    // Standalone script has no active spreadsheet; open by ID below.
  }
  return SpreadsheetApp.openById(PAYMENT_SHEET_ID);
}

function runPaymentWatcher_(opts) {
  const dryRun = Boolean(opts && opts.dryRun);
  const interactive = Boolean(opts && opts.interactive);

  const ss = _openOrdersSpreadsheet_();
  const ordersSheet = ss.getSheetByName('Orders');
  const vipSheet = ss.getSheetByName('Bread Subscriptions');
  const giftCardsSheet = ss.getSheetByName(GIFT_CARDS_SHEET_NAME);
  const logSheet = _ensurePaymentLogSheet_(ss);
  const aliasMap = _loadAliasMap_(ss);

  const processedIds = _getProcessedMessageIds_(logSheet);
  const query = buildPaymentSearchQuery_(PAYMENT_LOOKBACK_DAYS);
  const threads = GmailApp.search(query, 0, 50);

  const summary = {
    dryRun: dryRun,
    scannedMessages: 0,
    skippedAlreadyProcessed: 0,
    ignoredNonPayment: 0,
    matched: [],
    needsReview: [],
    vipUpdated: false,
  };

  // Load current sheet data once for matching (we update in-memory mirrors as matches occur)
  const orderRecords = _loadOrders_(ordersSheet);
  const vipRecords = _loadVips_(vipSheet);
  const giftCardRecords = _loadGiftCards_(giftCardsSheet);

  // Collect candidate messages oldest-first so chronological payments match cleanly
  const messages = [];
  for (let t = 0; t < threads.length; t++) {
    const threadMsgs = threads[t].getMessages();
    for (let m = 0; m < threadMsgs.length; m++) {
      messages.push(threadMsgs[m]);
    }
  }
  messages.sort(function (a, b) {
    return a.getDate().getTime() - b.getDate().getTime();
  });

  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i];
    const msgId = msg.getId();
    summary.scannedMessages++;

    if (processedIds[msgId]) {
      summary.skippedAlreadyProcessed++;
      continue;
    }

    const parsed = parsePaymentEmail({
      id: msgId,
      from: msg.getFrom(),
      subject: msg.getSubject(),
      date: msg.getDate(),
      body: msg.getPlainBody() || _stripHtml_(msg.getBody() || ''),
    });

    if (!parsed) {
      summary.ignoredNonPayment++;
      continue;
    }

    const match = matchPaymentToRecords(parsed, orderRecords, vipRecords, aliasMap, giftCardRecords);

    if (match.status === 'Matched') {
      if (!dryRun) {
        _applyMatchToSheets_(ordersSheet, vipSheet, giftCardsSheet, match, parsed);
        _appendPaymentLog_(logSheet, parsed, match);
        processedIds[msgId] = true;
      }
      // Mirror updates in memory so subsequent emails in the same run don't double-match
      _applyMatchInMemory_(orderRecords, vipRecords, giftCardRecords, match, parsed);
      if (match.updatedVip) summary.vipUpdated = true;
      summary.matched.push({ payment: parsed, match: match });
    } else {
      if (!dryRun) {
        _appendPaymentLog_(logSheet, parsed, match);
        processedIds[msgId] = true;
      }
      summary.needsReview.push({ payment: parsed, match: match });
    }
  }

  // Trigger Brevo list sync when any VIP renewed/activated
  if (!dryRun && summary.vipUpdated && SYNC_BREVO_ON_VIP_PAYMENT) {
    _triggerBrevoListSync_();
  }

  // Flag-First email alert to Greg only if unmatched/ambiguous payments need review
  if (!dryRun && summary.needsReview.length > 0) {
    _sendReviewAlertEmail_(summary.needsReview);
  }

  if (interactive) {
    _showSummaryAlert_(summary);
  }

  return summary;
}

// --- EMAIL PARSING (DIRECT + FORWARDED VENMO & ZELLE) ---

/**
 * Parse a Gmail message object {id, from, subject, date, body}.
 * Returns null if the email is NOT an incoming Venmo or Zelle payment confirmation.
 */
function parsePaymentEmail(msg) {
  const from = String(msg.from || '').trim();
  const subject = String(msg.subject || '').trim();
  const rawBody = String(msg.body || '');
  const cleanSubject = subject.replace(/^(?:(?:fwd?|re)\s*:\s*)+/i, '').trim();
  const body = rawBody.replace(/\r\n/g, '\n');

  // Hard-ignore Aiara Bakery's own outbound emails & receipts
  if (/greg@aiarabakery\.com/i.test(from) || /Order Received|VIP Order Confirmed|Welcome to the VIP/i.test(cleanSubject)) {
    return null;
  }

  // Hard-ignore outgoing payments / bank transfers / statements
  if (
    /^(?:You paid|You sent|You charged|You completed|VenmoStatement|Your external transfer|Mobile Deposit|Thanks for submitting your payment)/i.test(cleanSubject) ||
    /Your Zelle(?:®)? payment to\b/i.test(cleanSubject) ||
    /You sent \$[\d,.]+ to\b/i.test(cleanSubject)
  ) {
    return null;
  }

  // 1. Try Venmo incoming payment parser
  const venmo = _parseVenmoPayment_(from, cleanSubject, body, msg);
  if (venmo) return venmo;

  // 2. Try Zelle incoming payment parser
  const zelle = _parseZellePayment_(from, cleanSubject, body, msg);
  if (zelle) return zelle;

  return null;
}

function _parseVenmoPayment_(from, cleanSubject, body, msg) {
  const isVenmoSender = /venmo@venmo\.com/i.test(from) || /From:\s*Venmo\s*<venmo@venmo\.com>/i.test(body);

  // Verify it's truly an incoming credit (never an outgoing payment, request, or security email)
  if (/^You\s+paid\b|requested \$|charged you|remembered device|verify your email/i.test(cleanSubject)) {
    return null;
  }

  // Real Venmo incoming subject formats:
  //   1. "<Name> paid you $11.00"
  //   2. "<Name> paid your $12.00 request"
  //   3. "<Name> paid $20.00 to your Venmo account..."
  const subjMatch =
    cleanSubject.match(/^(.+?)\s+paid\s+you\s+\$([\d,]+(?:\.\d{1,2})?)$/i) ||
    cleanSubject.match(/^(.+?)\s+paid\s+your\s+\$([\d,]+(?:\.\d{1,2})?)\s+request$/i) ||
    cleanSubject.match(/^(.+?)\s+paid\s+\$([\d,]+(?:\.\d{1,2})?)\s+to\s+your\s+Venmo\s+account\b/i);

  if (!isVenmoSender && !subjMatch) {
    return null;
  }

  let payerName = '';
  let amount = null;

  if (subjMatch) {
    payerName = _cleanPayerName_(subjMatch[1]);
    amount = _parseDollarAmount_(subjMatch[2]);
  } else {
    // Fallback to body pattern: "<Name> paid You ... + $XX.XX"
    const bodyPaid = body.match(/([A-Za-z][A-Za-z .'\-]{1,60})\s+paid\s+You/i);
    const bodyAmt = body.match(/\+\s*\$([\d,]+(?:\.\d{1,2})?)/);
    if (bodyPaid && bodyAmt) {
      payerName = _cleanPayerName_(bodyPaid[1]);
      amount = _parseDollarAmount_(bodyAmt[1]);
    }
  }

  if (!payerName || amount === null || amount <= 0) {
    return null;
  }

  // Extract optional memo/note (text between "paid You" and "Transfer Date" or "See transaction")
  let memo = '';
  const memoMatch = body.match(/paid\s*\n?\s*You(?:\s*<[^>]+>)?\s*\n+([\s\S]{1,200}?)\n+\s*(?:Transfer Date|See transaction|Money credited|Like)/i);
  if (memoMatch) {
    memo = memoMatch[1]
      .replace(/<[^>]+>/g, ' ')
      .replace(/\[image:[^\]]*\]/gi, '')
      .replace(/\s+/g, ' ')
      .trim();
  }

  // Extract optional Venmo Payment ID
  const pidMatch = body.match(/Payment ID:\s*(\d+)/i);
  const paymentRef = pidMatch ? pidMatch[1] : '';

  return {
    messageId: msg.id || '',
    source: 'Venmo',
    payerName: payerName,
    payerEmail: '',
    amount: amount,
    date: msg.date instanceof Date ? msg.date : new Date(msg.date || Date.now()),
    dateStr: _formatSheetDate_(msg.date instanceof Date ? msg.date : new Date(msg.date || Date.now())),
    memo: memo,
    referenceId: paymentRef,
    subject: cleanSubject,
  };
}

function _parseZellePayment_(from, cleanSubject, body, msg) {
  const combined = cleanSubject + '\n' + body;
  const mentionsZelle = /\bzelle\b/i.test(combined);
  if (!mentionsZelle) {
    return null;
  }

  // Reject marketing, enrollment, or outgoing Zelle alerts
  if (
    /You sent\s+\$[\d,]+/i.test(cleanSubject) ||
    /payment has been sent to\b/i.test(body) ||
    /enroll(?:ed|ment)?\s+with\s+Zelle/i.test(cleanSubject) ||
    /request(?:ed)?\s+\$[\d,]+/i.test(cleanSubject)
  ) {
    return null;
  }

  let payerName = '';
  let amount = null;

  // Pattern A: "<Name> sent you $30.00 (with Zelle)" in subject or body
  const patA = combined.match(/([A-Z][A-Za-z .'\-]{1,60}?)\s+sent\s+you\s+\$([\d,]+(?:\.\d{1,2})?)/);
  // Pattern B: "You(?:'ve)? received (?:a )?(?:Zelle(?:®)? )?(?:payment of )?\$30.00 from <Name>"
  const patB = combined.match(/You(?:'ve|\s+have)?\s+received\s+(?:a\s+)?(?:Zelle(?:®)?\s+)?(?:payment\s+of\s+)?\$([\d,]+(?:\.\d{1,2})?)\s+from\s+([A-Z][A-Za-z .'\-]{1,60}?)(?:\.|,|\n| with | via | on | into )/i);
  // Pattern C: "Zelle(?:®)? payment from <Name>[: ]+\$30.00"
  const patC = combined.match(/Zelle(?:®)?\s+payment\s+from\s+([A-Z][A-Za-z .'\-]{1,60}?)[\s:\-]+\$([\d,]+(?:\.\d{1,2})?)/i);
  // Pattern D: Structured bank table lines ("From: <Name>" + "Amount: $30.00")
  const patDName = body.match(/(?:^|\n)\s*(?:From|Sender|Sent by)\s*:\s*([A-Za-z][A-Za-z .'\-]{1,60})/i);
  const patDAmt = body.match(/(?:^|\n)\s*(?:Amount|Payment Amount)\s*:\s*\$?([\d,]+(?:\.\d{1,2})?)/i);

  if (patA) {
    payerName = _cleanPayerName_(patA[1]);
    amount = _parseDollarAmount_(patA[2]);
  } else if (patB) {
    amount = _parseDollarAmount_(patB[1]);
    payerName = _cleanPayerName_(patB[2]);
  } else if (patC) {
    payerName = _cleanPayerName_(patC[1]);
    amount = _parseDollarAmount_(patC[2]);
  } else if (patDName && patDAmt && /received|deposited|credited|sent you/i.test(combined)) {
    payerName = _cleanPayerName_(patDName[1]);
    amount = _parseDollarAmount_(patDAmt[1]);
  }

  if (!payerName || amount === null || amount <= 0) {
    return null;
  }

  // Extract optional memo
  let memo = '';
  const memoMatch = body.match(/(?:^|\n)\s*(?:Memo|Note|Message)\s*:\s*([^\n]{1,160})/i);
  if (memoMatch) {
    memo = memoMatch[1].trim();
  }

  // Extract optional sender email if present (excluding Greg's own addresses)
  let payerEmail = '';
  const emailMatches = body.match(/[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}/g) || [];
  for (let i = 0; i < emailMatches.length; i++) {
    const em = emailMatches[i].toLowerCase();
    if (!/(?:aiarabakery\.com|breadbygreg@gmail\.com|geewillits@gmail\.com|zellepay\.com|chase\.com|bankofamerica\.com|wellsfargo\.com|capitalone\.com|pnc\.com|truist\.com|citi\.com|schwab\.com|novo\.co)/i.test(em)) {
      payerEmail = em;
      break;
    }
  }

  const refMatch = body.match(/(?:Confirmation|Transaction|Reference)\s*(?:Number|ID|#)\s*[:#]?\s*([A-Za-z0-9\-]{5,40})/i);

  return {
    messageId: msg.id || '',
    source: 'Zelle',
    payerName: payerName,
    payerEmail: payerEmail,
    amount: amount,
    date: msg.date instanceof Date ? msg.date : new Date(msg.date || Date.now()),
    dateStr: _formatSheetDate_(msg.date instanceof Date ? msg.date : new Date(msg.date || Date.now())),
    memo: memo,
    referenceId: refMatch ? refMatch[1] : '',
    subject: cleanSubject,
  };
}

// --- MATCHING ENGINE (ORDERS + VIP DUES + $4 UPGRADES) ---

/**
 * Match a parsed payment against open Orders and Bread Subscriptions (VIP roster).
 * Returns a structured match plan:
 *   { status: 'Matched' | 'Needs Review', matchType, orderRows: [...], vipRow: number|null,
 *     updatedVip: boolean, targetSummary: string, note: string }
 */
function matchPaymentToRecords(payment, orderRecords, vipRecords, aliasMap, giftCardRecords) {
  const amt = _roundCents_(payment.amount);
  const aliases = aliasMap || {};
  const giftCards = giftCardRecords || [];

  // Resolve any explicit alias -> canonical email
  const normPayer = _normalizeName_(payment.payerName);
  const aliasEmail = (aliases[normPayer] || payment.payerEmail || '').toLowerCase();

  // Find candidate pending Orders and VIP rows for this payer
  const customerPendingOrders = [];
  const customerUpgradeOrders = [];
  const matchedCustomerEmails = {};

  for (let i = 0; i < orderRecords.length; i++) {
    const ord = orderRecords[i];
    if (!ord.isPending && !ord.isPendingUpgrade) continue;
    if (_isCustomerMatch_(payment.payerName, aliasEmail, ord.name, ord.email)) {
      if (ord.isPending) customerPendingOrders.push(ord);
      if (ord.isPendingUpgrade) customerUpgradeOrders.push(ord);
      if (ord.email) matchedCustomerEmails[ord.email.toLowerCase()] = true;
    }
  }

  const matchingActiveVips = [];
  for (let v = 0; v < vipRecords.length; v++) {
    const vip = vipRecords[v];
    if (!/^active$/i.test(vip.status)) continue;
    if (_isCustomerMatch_(payment.payerName, aliasEmail, vip.name, vip.email)) {
      matchingActiveVips.push(vip);
      if (vip.email) matchedCustomerEmails[vip.email.toLowerCase()] = true;
    }
  }

  // Guardrail: if ambiguous across multiple distinct customer emails with no alias disambiguation
  const distinctEmails = Object.keys(matchedCustomerEmails);
  if (distinctEmails.length > 1 && !aliasEmail) {
    // Allow if the same person uses two emails (e.g. Joshua Bryant using aryadne.bryant@ + joshuambryant@)
    // only when matching against a single exact order or single Active VIP row; otherwise flag for review.
    const sameOrderAmount = customerPendingOrders.filter(function (o) { return _centsEq_(o.totalAmount, amt); });
    if (sameOrderAmount.length !== 1 && matchingActiveVips.length !== 1) {
      return {
        status: 'Needs Review',
        matchType: 'Ambiguous Customer',
        orderRows: [],
        vipRow: null,
        updatedVip: false,
        targetSummary: '',
        note: 'Matched multiple emails (' + distinctEmails.join(', ') + '); add an alias in "' + PAYMENT_ALIASES_SHEET_NAME + '" or mark manually.',
      };
    }
  }

  // 1. Exact single Pending Order match (prefer most recent order if multiple same-amount exist)
  const exactOrders = customerPendingOrders.filter(function (o) {
    return o.totalAmount !== null && _centsEq_(o.totalAmount, amt);
  });
  if (exactOrders.length >= 1) {
    const chosen = exactOrders[exactOrders.length - 1];
    return {
      status: 'Matched',
      matchType: 'Order Payment',
      orderRows: [chosen.rowNumber],
      vipRow: null,
      updatedVip: false,
      targetSummary: 'Orders!J' + chosen.rowNumber + ' (' + chosen.name + ')',
      note: 'Exact order total match ($' + amt.toFixed(2) + ')',
    };
  }

  // 2. VIP Monthly Dues ($30.00) or VIP Dues + Multi-grain Upgrade ($34.00) — ACTIVE VIPs ONLY
  const isVipDuesAmt = _centsEq_(amt, VIP_MONTHLY_DUES_AMOUNT);
  const isVipPlusUpgradeAmt = _centsEq_(amt, VIP_MONTHLY_DUES_AMOUNT + VIP_UPGRADE_AMOUNT);
  if ((isVipDuesAmt || isVipPlusUpgradeAmt) && matchingActiveVips.length === 1) {
    const vip = matchingActiveVips[0];
    const upgradeRows = [];
    if (isVipPlusUpgradeAmt && customerUpgradeOrders.length >= 1) {
      upgradeRows.push(customerUpgradeOrders[customerUpgradeOrders.length - 1].rowNumber);
    }
    const targets = ['Bread Subscriptions!C' + vip.rowNumber + ':D' + vip.rowNumber + ' (' + vip.name + ')'];
    if (upgradeRows.length) {
      targets.push('Orders!J' + upgradeRows[0] + ' (+$4 upgrade)');
    }
    return {
      status: 'Matched',
      matchType: upgradeRows.length ? 'VIP Dues + Upgrade' : 'VIP Monthly Dues',
      orderRows: upgradeRows,
      vipRow: vip.rowNumber,
      updatedVip: true,
      targetSummary: targets.join('; '),
      note: isVipPlusUpgradeAmt && !upgradeRows.length
        ? 'VIP dues matched ($34 received; no open $4 surcharge row found)'
        : 'Monthly VIP dues matched ($' + amt.toFixed(2) + ')',
    };
  }

  // 3. Multi-grain VIP $4.00 surcharge payment (single $4 or multiple $4s, e.g. $8 for 2 weeks)
  if (customerUpgradeOrders.length >= 1 && amt >= VIP_UPGRADE_AMOUNT && _centsEq_(amt % VIP_UPGRADE_AMOUNT, 0)) {
    const countNeeded = Math.round(amt / VIP_UPGRADE_AMOUNT);
    if (countNeeded <= customerUpgradeOrders.length) {
      const chosenRows = customerUpgradeOrders
        .slice(customerUpgradeOrders.length - countNeeded)
        .map(function (o) { return o.rowNumber; });
      return {
        status: 'Matched',
        matchType: 'VIP Upgrade ($4)',
        orderRows: chosenRows,
        vipRow: null,
        updatedVip: false,
        targetSummary: chosenRows.map(function (r) { return 'Orders!J' + r; }).join(', '),
        note: 'Cleared ' + countNeeded + ' pending $4 Multi-grain upgrade(s)',
      };
    }
  }

  // 4. Combined payment covering multiple open Pending Orders for the same customer (e.g., $11 + $12 = $23)
  if (customerPendingOrders.length >= 2) {
    const combo = _findExactOrderSubset_(customerPendingOrders, amt);
    if (combo) {
      const rows = combo.map(function (o) { return o.rowNumber; });
      return {
        status: 'Matched',
        matchType: 'Combined Orders',
        orderRows: rows,
        vipRow: null,
        updatedVip: false,
        targetSummary: rows.map(function (r) { return 'Orders!J' + r; }).join(', '),
        note: 'Combined ' + rows.length + ' pending orders totaling $' + amt.toFixed(2),
      };
    }
  }

  // 4b. Pending Gift Card Purchase match (single card OR multi-card batch from same purchaser)
  const memoSerialMatch = String(payment.memo || '').match(/\b(AB-\d{3,6}(?:-[A-Z0-9]{3,6})?)\b/i);
  const memoSerial = memoSerialMatch ? memoSerialMatch[1].toUpperCase() : '';
  const pendingCards = giftCards.filter(function (gc) {
    return gc.isPendingPayment && gc.initialValue !== null;
  });

  // Single pending gift card exact match (by serial in memo OR purchaser name + exact amount)
  const matchingSingleGc = pendingCards.filter(function (gc) {
    if (!_centsEq_(gc.initialValue, amt)) return false;
    if (memoSerial && gc.serialId === memoSerial) return true;
    return _isCustomerMatch_(payment.payerName, aliasEmail, gc.purchaserName, gc.purchaserContact);
  });
  if (matchingSingleGc.length === 1) {
    const gc = matchingSingleGc[0];
    return {
      status: 'Matched',
      matchType: 'Gift Card Purchase',
      orderRows: [],
      vipRow: null,
      giftCardRow: gc.rowNumber,
      giftCardRows: [gc.rowNumber],
      updatedVip: false,
      targetSummary: GIFT_CARDS_SHEET_NAME + '!F' + gc.rowNumber + ' (' + gc.serialId + ')',
      note: 'Activated gift certificate ' + gc.serialId + ' ($' + amt.toFixed(2) + ')',
    };
  }

  // Multi-card pending batch from same purchaser (e.g., 4 x $25 = $100 Venmo/Zelle)
  const purchaserPendingCards = pendingCards.filter(function (gc) {
    return _isCustomerMatch_(payment.payerName, aliasEmail, gc.purchaserName, gc.purchaserContact);
  });
  if (purchaserPendingCards.length >= 2) {
    const batchSum = _roundCents_(purchaserPendingCards.reduce(function (acc, gc) {
      return acc + gc.initialValue;
    }, 0));
    if (_centsEq_(batchSum, amt)) {
      const gcRows = purchaserPendingCards.map(function (gc) { return gc.rowNumber; });
      const serialList = purchaserPendingCards.map(function (gc) { return gc.serialId; }).join(', ');
      return {
        status: 'Matched',
        matchType: 'Gift Card Batch Purchase',
        orderRows: [],
        vipRow: null,
        giftCardRow: gcRows[0],
        giftCardRows: gcRows,
        updatedVip: false,
        targetSummary: gcRows.map(function (r) { return GIFT_CARDS_SHEET_NAME + '!F' + r; }).join(', '),
        note: 'Activated ' + gcRows.length + ' gift certificates (' + serialList + ') totaling $' + amt.toFixed(2),
      };
    }
  }

  // 5. Fallback: Flag-First (NEVER guess!)
  // Paused and Pending Bread Subscriptions rows are treated identically to standard a la carte customers.
  let reason = 'No open/unpaid order matching "' + payment.payerName + '" ($' + amt.toFixed(2) + ')';
  if (customerPendingOrders.length > 0) {
    const openAmounts = customerPendingOrders.map(function (o) { return '$' + (o.totalAmount || 0).toFixed(2); }).join(', ');
    reason = 'Found customer "' + payment.payerName + '" with open order(s) [' + openAmounts + '], but payment was $' + amt.toFixed(2);
  } else if (matchingActiveVips.length > 0) {
    reason = 'Found Active VIP "' + matchingActiveVips[0].name + '", but $' + amt.toFixed(2) + ' did not match an open order or $30 VIP dues';
  }

  return {
    status: 'Needs Review',
    matchType: 'Unmatched',
    orderRows: [],
    vipRow: null,
    giftCardRow: null,
    updatedVip: false,
    targetSummary: '',
    note: reason,
  };
}

// --- SHEET READ / WRITE HELPERS ---

function _loadOrders_(sheet) {
  if (!sheet) return [];
  const values = sheet.getDataRange().getValues();
  const records = [];
  // Columns (0-indexed): 0=Time Stamp, 1=Name, 2=Contact, 3=Order Summary, ..., 6=Subscription, 8=Order Total, 9=Payment Status
  for (let r = 1; r < values.length; r++) {
    const row = values[r];
    const name = String(row[1] || '').trim();
    const email = String(row[2] || '').trim().toLowerCase();
    const subscriptionCol = String(row[6] || '').trim();
    const totalRaw = String(row[8] || '').trim();
    const status = String(row[9] || '').trim();
    if (!name && !email) continue;

    // Fully paid gift certificate orders (e.g., "Paid (GC AB-001)") have no Pending token -> ignored automatically.
    const gcSplitMatch = status.match(/^(?:GC|Gift\s*Cert(?:ificate)?)\s+([A-Z0-9\-]+)/i);
    const isGiftCardSplit = Boolean(gcSplitMatch);
    const gcSerial = gcSplitMatch ? gcSplitMatch[1].toUpperCase() : '';

    const pendingBalanceMatch = status.match(/pending\s*\$([\d,]+(?:\.\d{1,2})?)/i);
    const pendingBalance = pendingBalanceMatch ? _parseDollarAmount_(pendingBalanceMatch[1]) : null;

    // Only treat $4.00 pending as a VIP Multi-grain upgrade when it's actually a VIP row (never a GC split remainder!)
    const isVipRow = /vip/i.test(subscriptionCol) || /^paid\s*\(\s*pending\s*\$4(?:\.00)?\s*\)$/i.test(status);
    const isPendingUpgrade = !isGiftCardSplit && isVipRow && pendingBalance !== null && _centsEq_(pendingBalance, VIP_UPGRADE_AMOUNT);
    const isPending = /^pending$/i.test(status) || (pendingBalance !== null && !isPendingUpgrade);
    const totalAmount = (pendingBalance !== null && !isPendingUpgrade)
      ? pendingBalance
      : _parseDollarAmount_(totalRaw);

    records.push({
      rowNumber: r + 1,
      name: name,
      email: email,
      totalRaw: totalRaw,
      totalAmount: totalAmount,
      status: status,
      isPending: isPending,
      isPendingUpgrade: isPendingUpgrade,
      isGiftCardSplit: isGiftCardSplit,
      gcSerial: gcSerial,
    });
  }
  return records;
}

function _loadGiftCards_(sheet) {
  if (!sheet) return [];
  const values = sheet.getDataRange().getValues();
  const records = [];
  // Columns: 0=Serial ID, 1=Issue Date, 2=Purchaser Name, 3=Purchaser Contact,
  //          4=Recipient Name, 5=Purchase Payment, 6=Initial Value
  for (let r = 1; r < values.length; r++) {
    const row = values[r];
    const serialId = String(row[0] || '').trim().toUpperCase();
    if (!serialId) continue;
    const purchasePayment = String(row[5] || '').trim();
    records.push({
      rowNumber: r + 1,
      serialId: serialId,
      purchaserName: String(row[2] || '').trim(),
      purchaserContact: String(row[3] || '').trim().toLowerCase(),
      recipientName: String(row[4] || '').trim(),
      purchasePayment: purchasePayment,
      isPendingPayment: /pending/i.test(purchasePayment),
      initialValue: _parseDollarAmount_(row[6]),
    });
  }
  return records;
}

function _loadVips_(sheet) {
  if (!sheet) return [];
  const values = sheet.getDataRange().getValues();
  const records = [];
  // Columns: 0=Name, 1=Email, 2=Status, 3=Last Date Paid
  for (let r = 1; r < values.length; r++) {
    const row = values[r];
    const name = String(row[0] || '').trim();
    const email = String(row[1] || '').trim().toLowerCase();
    const status = String(row[2] || '').trim();
    const lastPaid = String(row[3] || '').trim();
    if (!name && !email) continue;
    records.push({
      rowNumber: r + 1,
      name: name,
      email: email,
      status: status,
      lastPaid: lastPaid,
    });
  }
  return records;
}

function _loadAliasMap_(ss) {
  const map = {};
  const keys = Object.keys(DEFAULT_PAYMENT_ALIASES);
  for (let i = 0; i < keys.length; i++) {
    map[_normalizeName_(keys[i])] = DEFAULT_PAYMENT_ALIASES[keys[i]].toLowerCase();
  }
  const sheet = ss.getSheetByName(PAYMENT_ALIASES_SHEET_NAME);
  if (!sheet) return map;
  const values = sheet.getDataRange().getValues();
  for (let r = 1; r < values.length; r++) {
    const alias = _normalizeName_(values[r][0]);
    const email = String(values[r][1] || '').trim().toLowerCase();
    if (alias && email) {
      map[alias] = email;
    }
  }
  return map;
}

function _ensurePaymentLogSheet_(ss) {
  let sheet = ss.getSheetByName(PAYMENT_LOG_SHEET_NAME);
  if (!sheet) {
    sheet = ss.insertSheet(PAYMENT_LOG_SHEET_NAME);
    sheet.appendRow([
      'Processed At',
      'Gmail Message ID',
      'Payment Date',
      'Source',
      'Payer Name',
      'Amount',
      'Memo / Note',
      'Match Type',
      'Updated Cell(s)',
      'Status',
      'Details',
    ]);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function _getProcessedMessageIds_(logSheet) {
  const map = {};
  const lastRow = logSheet.getLastRow();
  if (lastRow < 2) return map;
  const ids = logSheet.getRange(2, 2, lastRow - 1, 1).getValues();
  for (let i = 0; i < ids.length; i++) {
    const id = String(ids[i][0] || '').trim();
    if (id) map[id] = true;
  }
  return map;
}

function _applyMatchToSheets_(ordersSheet, vipSheet, giftCardsSheet, match, payment) {
  if (ordersSheet && match.orderRows && match.orderRows.length) {
    for (let i = 0; i < match.orderRows.length; i++) {
      const cell = ordersSheet.getRange(match.orderRows[i], 10);
      const current = String(cell.getValues()[0][0] || '').trim();
      const gcMatch = current.match(/^(?:GC|Gift\s*Cert(?:ificate)?)\s+([A-Z0-9\-]+)/i);
      const newStatus = gcMatch
        ? 'Paid (GC ' + gcMatch[1].toUpperCase() + ' + ' + payment.source + ')'
        : 'Paid';
      cell.setValue(newStatus);
    }
  }
  if (vipSheet && match.vipRow) {
    vipSheet.getRange(match.vipRow, 3).setValue('Active');
    vipSheet.getRange(match.vipRow, 4).setValue(payment.dateStr);
  }
  const gcRows = (match.giftCardRows && match.giftCardRows.length)
    ? match.giftCardRows
    : (match.giftCardRow ? [match.giftCardRow] : []);
  if (giftCardsSheet && gcRows.length) {
    for (let g = 0; g < gcRows.length; g++) {
      giftCardsSheet.getRange(gcRows[g], 6).setValue('Paid (' + payment.source + ')');
    }
  }
}

function _applyMatchInMemory_(orderRecords, vipRecords, giftCardRecords, match, payment) {
  for (let i = 0; i < match.orderRows.length; i++) {
    const rowNum = match.orderRows[i];
    for (let j = 0; j < orderRecords.length; j++) {
      if (orderRecords[j].rowNumber === rowNum) {
        orderRecords[j].status = orderRecords[j].isGiftCardSplit
          ? 'Paid (GC ' + orderRecords[j].gcSerial + ' + ' + payment.source + ')'
          : 'Paid';
        orderRecords[j].isPending = false;
        orderRecords[j].isPendingUpgrade = false;
      }
    }
  }
  if (match.vipRow) {
    for (let v = 0; v < vipRecords.length; v++) {
      if (vipRecords[v].rowNumber === match.vipRow) {
        vipRecords[v].status = 'Active';
        vipRecords[v].lastPaid = payment.dateStr;
      }
    }
  }
  const gcRows = (match.giftCardRows && match.giftCardRows.length)
    ? match.giftCardRows
    : (match.giftCardRow ? [match.giftCardRow] : []);
  if (gcRows.length && giftCardRecords) {
    for (let g = 0; g < giftCardRecords.length; g++) {
      if (gcRows.indexOf(giftCardRecords[g].rowNumber) !== -1) {
        giftCardRecords[g].purchasePayment = 'Paid (' + payment.source + ')';
        giftCardRecords[g].isPendingPayment = false;
      }
    }
  }
}

function _appendPaymentLog_(logSheet, payment, match) {
  logSheet.appendRow([
    _formatTimestamp_(new Date()),
    payment.messageId,
    payment.dateStr,
    payment.source,
    payment.payerName,
    '$' + payment.amount.toFixed(2),
    payment.memo || '',
    match.matchType,
    match.targetSummary || '',
    match.status,
    match.note || '',
  ]);
}

function _getPaymentCronSecret_() {
  try {
    if (typeof PropertiesService !== 'undefined') {
      const prop = PropertiesService.getScriptProperties().getProperty('CRON_SECRET');
      if (prop && String(prop).trim()) return String(prop).trim();
    }
  } catch (e) {
    // Fall back to PAYMENT_CRON_SECRET constant
  }
  return PAYMENT_CRON_SECRET;
}

function _triggerBrevoListSync_() {
  try {
    const options = { method: 'post', muteHttpExceptions: true, headers: {} };
    const secret = _getPaymentCronSecret_();
    if (secret) {
      options.headers['Authorization'] = 'Bearer ' + secret;
    }
    UrlFetchApp.fetch(PAYMENT_SYNC_BASE_URL + '/tasks/sync-lists', options);
  } catch (e) {
    Logger.log('Brevo sync trigger error: ' + e);
  }
}

function _sendReviewAlertEmail_(reviewItems) {
  try {
    const lines = [
      'Aiara Bakery Payment Watcher spotted ' + reviewItems.length + ' payment(s) that need quick manual review:',
      '',
    ];
    for (let i = 0; i < reviewItems.length; i++) {
      const p = reviewItems[i].payment;
      const m = reviewItems[i].match;
      lines.push(
        '• ' + p.dateStr + ' | ' + p.source + ' | ' + p.payerName + ' | $' + p.amount.toFixed(2) +
        (p.memo ? ' (Note: "' + p.memo + '")' : '') +
        '\n  Reason: ' + m.note
      );
    }
    lines.push('');
    lines.push('Check the "Payment Log" tab in Aiara Bakery Orders. To teach the watcher a nickname/spouse name, add a row to the "Payment Aliases" tab (Col A = Venmo/Zelle Name, Col B = Customer Email).');

    MailApp.sendEmail({
      to: PAYMENT_OWNER_EMAIL,
      subject: 'Aiara Bakery Payments: ' + reviewItems.length + ' Payment(s) Need Review',
      body: lines.join('\n'),
    });
  } catch (e) {
    Logger.log('Failed to send review alert email: ' + e);
  }
}

function _showSummaryAlert_(summary) {
  const ui = SpreadsheetApp.getUi();
  const title = summary.dryRun ? 'Payment Watcher — Dry Run Preview' : 'Payment Watcher Complete';
  const lines = [
    'Scanned: ' + summary.scannedMessages + ' message(s)',
    'Already logged: ' + summary.skippedAlreadyProcessed,
    'Matched: ' + summary.matched.length,
    'Needs Review: ' + summary.needsReview.length,
  ];
  if (summary.matched.length > 0) {
    lines.push('\nMatched:');
    for (let i = 0; i < summary.matched.length; i++) {
      const item = summary.matched[i];
      lines.push('• ' + item.payment.payerName + ' ($' + item.payment.amount.toFixed(2) + ', ' + item.payment.source + ') -> ' + item.match.targetSummary);
    }
  }
  if (summary.needsReview.length > 0) {
    lines.push('\nNeeds Review:');
    for (let j = 0; j < summary.needsReview.length; j++) {
      const r = summary.needsReview[j];
      lines.push('• ' + r.payment.payerName + ' ($' + r.payment.amount.toFixed(2) + '): ' + r.match.note);
    }
  }
  ui.alert(title, lines.join('\n'), ui.ButtonSet.OK);
}

// --- NAME & AMOUNT MATCHING UTILITIES ---

function _normalizeName_(name) {
  return String(name || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function _cleanPayerName_(raw) {
  return String(raw || '')
    .replace(/<[^>]+>/g, '')
    .replace(/^from\s+/i, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function _isCustomerMatch_(payerName, aliasEmail, recordName, recordEmail) {
  const recEmail = String(recordEmail || '').trim().toLowerCase();
  if (aliasEmail && recEmail && aliasEmail === recEmail) {
    return true;
  }

  const pNorm = _normalizeName_(payerName);
  const rNorm = _normalizeName_(recordName);
  if (!pNorm || !rNorm) return false;
  if (pNorm === rNorm) return true;

  const pTokens = pNorm.split(' ');
  const rTokens = rNorm.split(' ');

  // Single-word sheet name (e.g. "Lily", "Drew", "Paige") matching payer's first name
  if (rTokens.length === 1 && rTokens[0].length >= 3 && pTokens[0] === rTokens[0]) {
    return true;
  }
  if (pTokens.length === 1 && pTokens[0].length >= 3 && rTokens[0] === pTokens[0]) {
    return true;
  }

  // Same last name + matching first name or nickname prefix (e.g. "Jenni Chaves" <-> "Jennifer Chaves")
  if (pTokens.length >= 2 && rTokens.length >= 2) {
    const pLast = pTokens[pTokens.length - 1];
    const rLast = rTokens[rTokens.length - 1];
    if (pLast === rLast) {
      const pFirst = pTokens[0];
      const rFirst = rTokens[0];
      if (pFirst === rFirst) return true;
      if (pFirst.length >= 3 && rFirst.length >= 3 && (rFirst.indexOf(pFirst) === 0 || pFirst.indexOf(rFirst) === 0)) {
        return true;
      }
      // First initial match (e.g. "A Bryant" <-> "Aryadne Bryant")
      if ((pFirst.length === 1 && rFirst[0] === pFirst) || (rFirst.length === 1 && pFirst[0] === rFirst)) {
        return true;
      }
    }
  }

  return false;
}

function _findExactOrderSubset_(orders, targetAmount) {
  const targetCents = Math.round(targetAmount * 100);
  // Check up to the 8 most recent pending orders for this customer to keep search instant
  const pool = orders.slice(-8);
  const n = pool.length;

  function dfs(idx, sum, picked) {
    if (sum === targetCents && picked.length >= 2) return picked;
    if (sum > targetCents || idx >= n) return null;
    const amt = pool[idx].totalAmount;
    if (amt !== null && amt > 0) {
      const withItem = dfs(idx + 1, sum + Math.round(amt * 100), picked.concat([pool[idx]]));
      if (withItem) return withItem;
    }
    return dfs(idx + 1, sum, picked);
  }
  return dfs(0, 0, []);
}

function _parseDollarAmount_(val) {
  if (typeof val === 'number' && !isNaN(val)) return _roundCents_(val);
  const cleaned = String(val || '').replace(/[$,\s]/g, '');
  if (!/^\d+(?:\.\d{1,2})?$/.test(cleaned)) return null;
  const num = parseFloat(cleaned);
  return isNaN(num) ? null : _roundCents_(num);
}

function _roundCents_(num) {
  return Math.round(num * 100) / 100;
}

function _centsEq_(a, b) {
  if (a === null || b === null) return false;
  return Math.round(a * 100) === Math.round(b * 100);
}

function _stripHtml_(html) {
  return String(html || '')
    .replace(/<style[\s\S]*?<\/style>/gi, ' ')
    .replace(/<script[\s\S]*?<\/script>/gi, ' ')
    .replace(/<[^>]+>/g, '\n')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/\n{3,}/g, '\n\n');
}

function _formatSheetDate_(dt) {
  const mm = String(dt.getMonth() + 1).padStart(2, '0');
  const dd = String(dt.getDate()).padStart(2, '0');
  const yyyy = dt.getFullYear();
  return mm + '/' + dd + '/' + yyyy;
}

function _formatTimestamp_(dt) {
  const hh = String(dt.getHours()).padStart(2, '0');
  const mi = String(dt.getMinutes()).padStart(2, '0');
  const ss = String(dt.getSeconds()).padStart(2, '0');
  return _formatSheetDate_(dt) + ' ' + hh + ':' + mi + ':' + ss;
}

// Export hooks for automated Node.js unit testing (ignored by Google Apps Script runtime)
if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    buildPaymentSearchQuery_,
    parsePaymentEmail,
    matchPaymentToRecords,
    runPaymentWatcher_,
    watchPaymentEmails,
    checkPaymentsNow,
    previewPaymentsDryRun,
    _isCustomerMatch_,
    _parseDollarAmount_,
  };
}
