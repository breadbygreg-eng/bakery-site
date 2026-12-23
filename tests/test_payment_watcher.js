const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const GS_PATH = path.join(__dirname, '..', 'scripts', 'payment_watcher.gs');
const GS_SOURCE = fs.readFileSync(GS_PATH, 'utf8');

class FakeSheet {
  constructor(name, rows) {
    this.name = name;
    this.rows = rows.map((r) => [...r]);
    this.frozenRows = 0;
  }
  getName() { return this.name; }
  getLastRow() { return this.rows.length; }
  getDataRange() {
    return { getValues: () => this.rows.map((r) => [...r]) };
  }
  getRange(row, col, numRows = 1, numCols = 1) {
    const self = this;
    return {
      getValues() {
        const out = [];
        for (let r = 0; r < numRows; r++) {
          const line = self.rows[row - 1 + r] || [];
          const slice = [];
          for (let c = 0; c < numCols; c++) {
            slice.push(line[col - 1 + c] !== undefined ? line[col - 1 + c] : '');
          }
          out.push(slice);
        }
        return out;
      },
      setValue(val) {
        while (self.rows.length < row) self.rows.push([]);
        const target = self.rows[row - 1];
        while (target.length < col) target.push('');
        target[col - 1] = val;
      },
    };
  }
  appendRow(values) {
    this.rows.push([...values]);
  }
  setFrozenRows(n) {
    this.frozenRows = n;
  }
}

class FakeSpreadsheet {
  constructor(sheets) {
    this.sheets = {};
    for (const s of sheets) this.sheets[s.name] = s;
  }
  getSheetByName(name) {
    return this.sheets[name] || null;
  }
  insertSheet(name) {
    const s = new FakeSheet(name, []);
    this.sheets[name] = s;
    return s;
  }
}

function makeFakeMessage({ id, from, subject, date, body }) {
  return {
    getId: () => id,
    getFrom: () => from,
    getSubject: () => subject,
    getDate: () => (date instanceof Date ? date : new Date(date)),
    getPlainBody: () => body,
    getBody: () => body,
  };
}

function loadWatcherSandbox(opts = {}) {
  const sentEmails = [];
  const fetchCalls = [];
  const alerts = [];
  const threads = (opts.messages || []).map((m) => ({
    getMessages: () => [makeFakeMessage(m)],
  }));

  const ss = opts.spreadsheet || new FakeSpreadsheet([
    new FakeSheet('Orders', [['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status']]),
    new FakeSheet('Bread Subscriptions', [['Name', 'Email', 'Status', 'Last Date Paid']]),
  ]);

  const sandbox = {
    module: { exports: {} },
    exports: {},
    Logger: { log: () => {} },
    GmailApp: {
      search: (query) => {
        sandbox._lastQuery = query;
        return threads;
      },
    },
    SpreadsheetApp: {
      getActiveSpreadsheet: () => ss,
      openById: () => ss,
      getUi: () => ({
        ButtonSet: { OK: 'OK' },
        alert: (title, msg) => alerts.push({ title, msg }),
      }),
    },
    MailApp: {
      sendEmail: (payload) => sentEmails.push(payload),
    },
    UrlFetchApp: {
      fetch: (url, fetchOpts) => {
        fetchCalls.push({ url, opts: fetchOpts });
        return { getResponseCode: () => 200, getContentText: () => '{"ok":true}' };
      },
    },
  };

  vm.runInNewContext(GS_SOURCE, sandbox, { filename: 'payment_watcher.gs' });
  return {
    api: sandbox.module.exports,
    ss,
    sentEmails,
    fetchCalls,
    alerts,
    getLastQuery: () => sandbox._lastQuery,
  };
}

test('parses real forwarded Venmo email format', () => {
  const { api } = loadWatcherSandbox();
  const parsed = api.parsePaymentEmail({
    id: 'msg-venmo-fwd-1',
    from: 'Gregory Willits <geewillits@gmail.com>',
    subject: 'Fwd: Jenni Chaves paid you $9.00',
    date: new Date('2026-12-08T15:00:00Z'),
    body: `---------- Forwarded message ---------
From: Venmo <venmo@venmo.com>
Date: Tue, Dec 8, 2026 at 8:13 PM
Subject: Jenni Chaves paid you $9.00
To: <geewillits@gmail.com>

Jenni Chaves
paid
You

🍞 Country bread
Transfer Date and Amount:
Dec 08, 2026 EST · + $9.00

Money credited to your Venmo account.
Payment ID: 3997175270960612874`,
  });

  assert.ok(parsed);
  assert.equal(parsed.source, 'Venmo');
  assert.equal(parsed.payerName, 'Jenni Chaves');
  assert.equal(parsed.amount, 9.0);
  assert.equal(parsed.memo, '🍞 Country bread');
  assert.equal(parsed.referenceId, '3997175270960612874');

  // Venmo fulfilled request format
  const reqPaid = api.parsePaymentEmail({
    id: 'msg-venmo-req-1',
    from: 'Venmo <venmo@venmo.com>',
    subject: 'Joshua Bryant paid your $12.00 request',
    date: new Date('2026-12-08T15:00:00Z'),
    body: 'Joshua Bryant paid your request.',
  });
  assert.ok(reqPaid);
  assert.equal(reqPaid.source, 'Venmo');
  assert.equal(reqPaid.payerName, 'Joshua Bryant');
  assert.equal(reqPaid.amount, 12.0);

  // Venmo "paid $X to your Venmo account" format
  const acctPaid = api.parsePaymentEmail({
    id: 'msg-venmo-acct-1',
    from: 'Venmo <venmo@venmo.com>',
    subject: 'Justin Willits paid $20.00 to your Venmo account. Leave it in Venmo or transfer it to your bank account.',
    date: new Date('2026-12-08T15:00:00Z'),
    body: 'Justin Willits paid you.',
  });
  assert.ok(acctPaid);
  assert.equal(acctPaid.source, 'Venmo');
  assert.equal(acctPaid.payerName, 'Justin Willits');
  assert.equal(acctPaid.amount, 20.0);

  // Outgoing Venmo payment -> ignored
  assert.equal(api.parsePaymentEmail({
    id: 'msg-venmo-out-1',
    from: 'Venmo <venmo@venmo.com>',
    subject: 'You paid Kathryn Sandstrom $50.00',
    date: new Date('2026-12-08T15:00:00Z'),
    body: 'You paid Kathryn Sandstrom',
  }), null);
});

test('parses Zelle alerts across bank formats and ignores outgoing/non-payment emails', () => {
  const { api } = loadWatcherSandbox();

  // Chase style
  const z1 = api.parsePaymentEmail({
    id: 'z1',
    from: 'Chase <no.reply.alerts@chase.com>',
    subject: 'Drew Sample sent you $30.00 with Zelle',
    date: new Date('2026-12-01T14:00:00Z'),
    body: 'Drew Sample sent you $30.00 with Zelle.\nMemo: December VIP bread\nConfirmation Number: ZEL12345',
  });
  assert.ok(z1);
  assert.equal(z1.source, 'Zelle');
  assert.equal(z1.payerName, 'Drew Sample');
  assert.equal(z1.amount, 30.0);
  assert.equal(z1.memo, 'December VIP bread');

  // BofA / generic style
  const z2 = api.parsePaymentEmail({
    id: 'z2',
    from: 'Bank of America <onlinebanking@ealerts.bankofamerica.com>',
    subject: 'You received money with Zelle',
    date: new Date('2026-12-08T16:00:00Z'),
    body: "You've received a Zelle® payment of $15.00 from Jennifer Chaves. Memo: Multi-grain loaf",
  });
  assert.ok(z2);
  assert.equal(z2.source, 'Zelle');
  assert.equal(z2.payerName, 'Jennifer Chaves');
  assert.equal(z2.amount, 15.0);

  // Outgoing Zelle -> ignored
  assert.equal(api.parsePaymentEmail({
    id: 'out1',
    from: 'Chase <no.reply.alerts@chase.com>',
    subject: 'You sent $50.00 to John Smith with Zelle',
    date: new Date('2026-12-08T16:00:00Z'),
    body: 'Your Zelle payment to John Smith has been sent.',
  }), null);

  // Aiara Bakery own receipt mentioning Venmo/Zelle -> ignored
  assert.equal(api.parsePaymentEmail({
    id: 'receipt1',
    from: 'Aiara Bakery <greg@aiarabakery.com>',
    subject: '🍞 Aiara Bakery Order Received!',
    date: new Date('2026-12-08T16:00:00Z'),
    body: 'Total Due: $12.00. Venmo to @aiarabakery or Zelle to breadbygreg@gmail.com',
  }), null);

  // Novo mobile deposit -> ignored
  assert.equal(api.parsePaymentEmail({
    id: 'novo1',
    from: 'Novo <no-reply@novo.co>',
    subject: 'Mobile Deposit',
    date: new Date('2026-12-04T16:31:00Z'),
    body: 'We have received your check deposit for $183.00.',
  }), null);
});

test('end-to-end watcher updates Orders, VIP dues + $4 upgrades, aliases, review alerts, and deduplicates', () => {
  const ordersSheet = new FakeSheet('Orders', [
    ['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status'],
    ['12/7/2026 9:25:58', 'Enrique Gallego', 'enriquegallegoros@gmail.com', '1x Multi-grain Sandwich Loaf', 'WWS (Pickup)', 'Friday 12/11', 'Yes (VIP)', '', 'VIP Prepaid', 'Paid (Pending $4)'],
    ['12/7/2026 11:02:16', 'Marc Bromley', 'marc@example.com', '1x 100% Whole Wheat - Large', 'DC', 'Friday 12/11', 'No', '', '$11.00', 'Pending'],
    ['12/7/2026 13:12:51', 'Joshua Bryant', 'aryadne.bryant@gmail.com', '1x Farmers Bread', 'WWS (Pickup)', 'Friday 12/11', 'No', '', '$12.00', 'Pending'],
    ['12/8/2026 10:00:00', 'Jennifer Chaves', 'jchaves@washingtonwaldorf.org', '1x Multi-grain Sandwich Loaf', 'WWS (Pickup)', 'Friday 12/11', 'No', '', '$15.00', 'Pending'],
    ['12/8/2026 12:00:00', 'Eben Kaplan', 'ebenkaplan@gmail.com', '1x Country Bread - Large', 'WWS (Pickup)', 'Friday 12/11', 'No', '', '$11.00', 'Pending'],
    ['12/8/2026 12:05:00', 'Eben Kaplan', 'ebenkaplan@gmail.com', '1x Farmers Bread', 'WWS (Pickup)', 'Friday 12/11', 'No', '', '$12.00', 'Pending'],
  ]);

  const vipSheet = new FakeSheet('Bread Subscriptions', [
    ['Name', 'Email', 'Status', 'Last Date Paid'],
    ['Drew Sample', 'dsample@washingtonwaldorf.org', 'Active', ''],
    ['Enrique Gallego', 'enriquegallegoros@gmail.com', 'Active', ''],
  ]);

  const aliasSheet = new FakeSheet('Payment Aliases', [
    ['Payer Name', 'Customer Email'],
    ['M Bromley', 'marc@example.com'],
    ['Jenni Chaves', 'jchaves@washingtonwaldorf.org'],
  ]);

  const messages = [
    // 1. Custom alias sheet match -> Marc Bromley $11
    {
      id: 'm1',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'M Bromley paid you $11.00',
      date: new Date('2026-12-08T14:00:00Z'),
      body: 'M Bromley paid You\nBread\nTransfer Date and Amount: + $11.00',
    },
    // 2. Built-in nickname match -> Jenni Chaves $15
    {
      id: 'm2',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Fwd: Jenni Chaves paid you $15.00',
      date: new Date('2026-12-08T14:10:00Z'),
      body: 'From: Venmo <venmo@venmo.com>\nJenni Chaves paid You\nMulti-grain\nTransfer Date and Amount: + $15.00',
    },
    // 3. VIP monthly dues ($30) via Zelle -> Active VIP Drew Sample gets Last Date Paid set
    {
      id: 'm3',
      from: 'Chase <no.reply.alerts@chase.com>',
      subject: 'Drew Sample sent you $30.00 with Zelle',
      date: new Date('2026-12-08T14:20:00Z'),
      body: 'Drew Sample sent you $30.00 with Zelle. Memo: Dec VIP',
    },
    // 4. VIP dues + $4 Multi-grain upgrade ($34) -> Active VIP Enrique Gallego updates BOTH VIP sheet AND clears $4 order row!
    {
      id: 'm4',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Enrique Gallego paid you $34.00',
      date: new Date('2026-12-08T14:30:00Z'),
      body: 'Enrique Gallego paid You\nVIP + multigrain\nTransfer Date and Amount: + $34.00',
    },
    // 5. Combined payment covering 2 orders ($11 + $12 = $23) -> Eben Kaplan
    {
      id: 'm5',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Eben Kaplan paid you $23.00',
      date: new Date('2026-12-08T14:40:00Z'),
      body: 'Eben Kaplan paid You\n2 loaves\nTransfer Date and Amount: + $23.00',
    },
    // 6. Unmatched payment -> Flag-First Needs Review
    {
      id: 'm6',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Mystery Neighbor paid you $25.00',
      date: new Date('2026-12-08T14:50:00Z'),
      body: 'Mystery Neighbor paid You\nThanks!\nTransfer Date and Amount: + $25.00',
    },
  ];

  const ss = new FakeSpreadsheet([ordersSheet, vipSheet, aliasSheet]);
  const env = loadWatcherSandbox({ messages, spreadsheet: ss });

  // First, verify Dry Run mutates NOTHING
  const dryRes = env.api.previewPaymentsDryRun();
  assert.equal(dryRes.dryRun, true);
  assert.equal(dryRes.matched.length, 5);
  assert.equal(dryRes.needsReview.length, 1);
  assert.equal(ordersSheet.rows[2][9], 'Pending'); // Marc still Pending
  assert.equal(vipSheet.rows[1][3], '');           // Drew Last Date Paid still blank
  assert.equal(env.sentEmails.length, 0);
  assert.equal(env.fetchCalls.length, 0);

  // Now run live watcher
  const res = env.api.watchPaymentEmails();
  assert.equal(res.matched.length, 5);
  assert.equal(res.needsReview.length, 1);

  // Check Orders updated accurately
  assert.equal(ordersSheet.rows[1][9], 'Paid');    // Enrique $4 upgrade cleared
  assert.equal(ordersSheet.rows[2][9], 'Paid');    // Marc Bromley $11
  assert.equal(ordersSheet.rows[3][9], 'Pending'); // Joshua Bryant $12 (untouched!)
  assert.equal(ordersSheet.rows[4][9], 'Paid');    // Jennifer Chaves $15
  assert.equal(ordersSheet.rows[5][9], 'Paid');    // Eben Kaplan $11
  assert.equal(ordersSheet.rows[6][9], 'Paid');    // Eben Kaplan $12

  // Check Bread Subscriptions updated accurately
  assert.equal(vipSheet.rows[1][2], 'Active');
  assert.equal(vipSheet.rows[1][3], '12/08/2026');
  assert.equal(vipSheet.rows[2][2], 'Active');
  assert.equal(vipSheet.rows[2][3], '12/08/2026');

  // Check Brevo sync called once & Flag-First alert emailed ONLY to Greg
  assert.equal(env.fetchCalls.length, 1);
  assert.match(env.fetchCalls[0].url, /\/tasks\/sync-lists$/);
  assert.equal(env.sentEmails.length, 1);
  assert.equal(env.sentEmails[0].to, 'greg@aiarabakery.com');
  assert.match(env.sentEmails[0].body, /Mystery Neighbor/);

  // Check Payment Log created with 6 data rows + header
  const logSheet = ss.getSheetByName('Payment Log');
  assert.ok(logSheet);
  assert.equal(logSheet.rows.length, 7);

  // Idempotency check: second run skips all 6 messages & sends zero new emails/syncs
  const res2 = env.api.watchPaymentEmails();
  assert.equal(res2.skippedAlreadyProcessed, 6);
  assert.equal(res2.matched.length, 0);
  assert.equal(res2.needsReview.length, 0);
  assert.equal(env.sentEmails.length, 1);
  assert.equal(env.fetchCalls.length, 1);
});

test('Paused and Pending Bread Subscriptions rows skip $30 VIP dues and behave as standard a la carte orders', () => {
  const ordersSheet = new FakeSheet('Orders', [
    ['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status'],
    ['12/4/2026 18:50:22', 'Torie Gorges', 'torie.gorges@gmail.com', '1x Country Bread - Large', 'WWS (Pickup)', 'Friday 12/11', 'Yes', '', '$11.00', 'Paid'],
    ['12/7/2026 12:25:12', 'Tarina Szemzo', 'tarinaszem@gmail.com', '1x Country Bread - Large', 'WWS (Pickup)', 'Friday 12/11', 'Yes', '', '$11.00', 'Paid'],
    ['12/8/2026 11:00:00', 'Pending Buyer', 'pendingbuyer@example.com', '1x Farmers Bread', 'WWS (Pickup)', 'Friday 12/11', 'Yes', '', '$12.00', 'Pending'],
  ]);

  const vipSheet = new FakeSheet('Bread Subscriptions', [
    ['Name', 'Email', 'Status', 'Last Date Paid'],
    ['Torie Gorges', 'torie.gorges@gmail.com', 'Paused', ''],
    ['Tarina Szemzo', 'tarinaszem@gmail.com', 'Pending', ''],
    ['Pending Buyer', 'pendingbuyer@example.com', 'Pending', ''],
    ['Paused Thirty', 'paused30@example.com', 'Paused', ''],
  ]);

  const messages = [
    // Paused customer with already-paid $11 order -> Needs Review WITHOUT mentioning $30 VIP dues
    {
      id: 'pp1',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Torie Gorges paid you $11.00',
      date: new Date('2026-12-08T14:00:00Z'),
      body: 'Torie Gorges paid You\nBread\nTransfer Date and Amount: + $11.00',
    },
    // Pending mid-month signup with already-paid $11 order -> Needs Review WITHOUT mentioning $30 VIP dues
    {
      id: 'pp2',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Tarina Szemzo paid you $11.00',
      date: new Date('2026-12-08T14:05:00Z'),
      body: 'Tarina Szemzo paid You\nLoaf\nTransfer Date and Amount: + $11.00',
    },
    // Pending mid-month signup with open $12 order -> matches Orders normally as a la carte
    {
      id: 'pp3',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Pending Buyer paid you $12.00',
      date: new Date('2026-12-08T14:10:00Z'),
      body: 'Pending Buyer paid You\nFarmers bread\nTransfer Date and Amount: + $12.00',
    },
    // Paused customer paying $30 -> must NOT match VIP dues or activate them
    {
      id: 'pp4',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Paused Thirty paid you $30.00',
      date: new Date('2026-12-08T14:15:00Z'),
      body: 'Paused Thirty paid You\nBread\nTransfer Date and Amount: + $30.00',
    },
  ];

  const ss = new FakeSpreadsheet([ordersSheet, vipSheet]);
  const env = loadWatcherSandbox({ messages, spreadsheet: ss });
  const res = env.api.watchPaymentEmails();

  assert.equal(res.matched.length, 1);
  assert.equal(res.matched[0].payment.payerName, 'Pending Buyer');
  assert.equal(ordersSheet.rows[3][9], 'Paid');

  // Ensure NONE of the Paused/Pending rows were activated or had Last Date Paid touched
  assert.equal(vipSheet.rows[1][2], 'Paused');
  assert.equal(vipSheet.rows[2][2], 'Pending');
  assert.equal(vipSheet.rows[3][2], 'Pending');
  assert.equal(vipSheet.rows[4][2], 'Paused');
  assert.equal(vipSheet.rows[4][3], '');
  assert.equal(env.fetchCalls.length, 0);

  // Ensure NONE of the Needs Review notes mention "$30 VIP dues" or "VIP"
  assert.equal(res.needsReview.length, 3);
  for (const item of res.needsReview) {
    assert.doesNotMatch(item.match.note, /VIP|dues/i);
    assert.match(item.match.note, /No open\/unpaid order matching/i);
  }
});

test('matches Paid (Pending $25.00) VIP Holiday Add-on balance automatically', () => {
  const ordersSheet = new FakeSheet('Orders', [
    ['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status'],
    ['12/14/2026 10:00:00', 'Drew Sample', 'dsample@washingtonwaldorf.org', '1x Country Bread - Large, 1x 100% Whole Rye Chocolate Chip Cookies - 6 ct. (Large)', 'WWS (Pickup)', 'Friday 12/18', 'Yes (VIP)', '', 'VIP + $25.00', 'Paid (Pending $25.00)'],
  ]);
  const vipSheet = new FakeSheet('Bread Subscriptions', [
    ['Name', 'Email', 'Status', 'Last Date Paid'],
    ['Drew Sample', 'dsample@washingtonwaldorf.org', 'Active', '12/01/2026'],
  ]);
  const messages = [
    {
      id: 'cookie-vip-1',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Drew Sample paid you $25.00',
      date: new Date('2026-12-14T16:00:00Z'),
      body: 'Drew Sample paid You\nRye cookies\nTransfer Date and Amount: + $25.00',
    },
  ];

  const ss = new FakeSpreadsheet([ordersSheet, vipSheet]);
  const env = loadWatcherSandbox({ messages, spreadsheet: ss });
  const res = env.api.watchPaymentEmails();

  assert.equal(res.matched.length, 1);
  assert.equal(res.needsReview.length, 0);
  assert.equal(ordersSheet.rows[1][9], 'Paid');
});

test('matches Andrew Sample alias for Drew Sample VIP extra loaf ($12.00)', () => {
  const ordersSheet = new FakeSheet('Orders', [
    ['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status'],
    ['12/14/2026 11:54:52', 'Drew Sample', 'dsample@washingtonwaldorf.org', '2x Farmers Bread (Large)', 'WWS (Pickup)', 'Friday 12/18 at Pickup', 'Yes (VIP)', '', 'VIP + $12.00', 'Paid (Pending $12.00)'],
  ]);
  const vipSheet = new FakeSheet('Bread Subscriptions', [
    ['Name', 'Email', 'Status', 'Last Date Paid'],
    ['Drew Sample', 'dsample@washingtonwaldorf.org', 'Active', '12/01/2026'],
  ]);
  const messages = [
    {
      id: 'drew-extra-loaf-1',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Andrew Sample paid you $12.00',
      date: new Date('2026-12-15T15:00:00Z'),
      body: 'Andrew Sample paid You\nFarmers loaf\nTransfer Date and Amount: + $12.00',
    },
  ];

  const aliasSheet = new FakeSheet('Payment Aliases', [
    ['Payer Name', 'Customer Email'],
    ['Andrew Sample', 'dsample@washingtonwaldorf.org'],
  ]);
  const ss = new FakeSpreadsheet([ordersSheet, vipSheet, aliasSheet]);
  const env = loadWatcherSandbox({ messages, spreadsheet: ss });
  const res = env.api.watchPaymentEmails();

  assert.equal(res.matched.length, 1);
  assert.equal(res.needsReview.length, 0);
  assert.equal(ordersSheet.rows[1][9], 'Paid');
});

test('Gift Certificate orders: ignores Paid (GC), clears $4 split without VIP collision, and activates Pending GC purchases', () => {
  const ordersSheet = new FakeSheet('Orders', [
    ['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status'],
    // Fully paid by gift certificate -> must NEVER be treated as pending
    ['12/18/2026 09:00:00', 'Linda Chen', 'linda@example.com', '1x Country Bread - Large', 'WWS (Pickup)', 'Friday', 'No', '', '$11.00', 'Paid (GC AB-001)'],
    // Split payment whose Venmo remainder happens to be $4.00 -> must clear as Order Payment and preserve GC serial
    ['12/18/2026 09:30:00', 'Marcus Lee', 'marcus@example.com', '1x Multi-grain Sandwich Loaf', 'WWS (Pickup)', 'Friday', 'No', '', '$15.00', 'GC AB-002 -$11.00 (Pending $4.00)'],
  ]);
  const vipSheet = new FakeSheet('Bread Subscriptions', [
    ['Name', 'Email', 'Status', 'Last Date Paid'],
  ]);
  const giftCardsSheet = new FakeSheet('Gift Cards', [
    ['Serial ID', 'Issue Date', 'Purchaser Name', 'Purchaser Contact', 'Recipient Name', 'Purchase Payment', 'Initial Value'],
    ['AB-001', '12/18/2026', 'Sarah Chen', 'sarah@example.com', 'Linda Chen', 'Paid (Venmo)', 50],
    ['AB-003', '12/18/2026', 'Elena Gomez', 'elena@example.com', 'Mom', 'Pending Payment', 50],
  ]);
  const messages = [
    // Split remainder $4.00 via Venmo
    {
      id: 'gc-split-4',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Marcus Lee paid you $4.00',
      date: new Date('2026-12-18T11:00:00Z'),
      body: 'Marcus Lee paid You\nRemainder for bread\nTransfer Date and Amount: + $4.00',
    },
    // Pending Gift Card Purchase ($50.00) via Zelle
    {
      id: 'gc-buy-50',
      from: 'Chase <no.reply.alerts@chase.com>',
      subject: 'Elena Gomez sent you $50.00 with Zelle',
      date: new Date('2026-12-18T12:00:00Z'),
      body: 'Elena Gomez sent you $50.00 with Zelle.\nMemo: Gift certificate AB-003',
    },
    // Unrelated $11 payment from Linda -> should NOT match her already Paid (GC AB-001) order
    {
      id: 'gc-already-paid',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Linda Chen paid you $11.00',
      date: new Date('2026-12-18T13:00:00Z'),
      body: 'Linda Chen paid You\nExtra\nTransfer Date and Amount: + $11.00',
    },
  ];

  const ss = new FakeSpreadsheet([ordersSheet, vipSheet, giftCardsSheet]);
  const env = loadWatcherSandbox({ messages, spreadsheet: ss });
  const res = env.api.watchPaymentEmails();

  assert.equal(res.matched.length, 2);
  assert.equal(res.matched[0].match.matchType, 'Order Payment');
  assert.equal(ordersSheet.rows[2][9], 'Paid (GC AB-002 + Venmo)');
  assert.equal(res.matched[1].match.matchType, 'Gift Card Purchase');
  assert.equal(giftCardsSheet.rows[2][5], 'Paid (Zelle)');
  // Linda's Paid (GC AB-001) row stayed untouched and did not falsely match
  assert.equal(ordersSheet.rows[1][9], 'Paid (GC AB-001)');
  assert.equal(res.needsReview.length, 1);
  assert.equal(res.needsReview[0].payment.payerName, 'Linda Chen');
});

test('GiftCards.gs serial numbering: legacy AB-001..AB-010 and 4-char security suffix for AB-011+', () => {
  const gcSource = fs.readFileSync(path.join(__dirname, '..', 'scripts', 'gift_cards.gs'), 'utf8');
  const sandbox = { module: { exports: {} }, exports: {} };
  vm.runInNewContext(gcSource, sandbox, { filename: 'gift_cards.gs' });
  const gc = sandbox.module.exports;

  assert.equal(gc._normalizeGiftCardSerial_('ab-1'), 'AB-001');
  assert.equal(gc._normalizeGiftCardSerial_('AB010'), 'AB-010');
  assert.equal(gc._normalizeGiftCardSerial_(' ab-11-7k4m '), 'AB-011-7K4M');
  assert.equal(gc._normalizeGiftCardSerial_('ab012-p9qx'), 'AB-012-P9QX');

  const emptySheet = new FakeSheet('Gift Cards', [['Serial ID']]);
  assert.equal(gc._nextGiftCardSerial_(emptySheet), 'AB-001');
  assert.equal(gc._findNextEmptyGiftCardRow_(emptySheet), 2);

  // After AB-010, next card is AB-011-XXXX with 4-char security suffix (no ambiguous 0/O/1/I/L)
  const batchTenSheet = new FakeSheet('Gift Cards', [
    ['Serial ID'],
    ['AB-001'],
    ['AB-010'],
  ]);
  const eleventh = gc._nextGiftCardSerial_(batchTenSheet);
  assert.match(eleventh, /^AB-011-[A-HJ-NP-Z2-9]{4}$/);
  assert.equal(gc._findNextEmptyGiftCardRow_(batchTenSheet), 4);
});

test('payment_watcher activates multi-card suffixed Gift Card batch purchase from one Venmo payment', () => {
  const ordersSheet = new FakeSheet('Orders', [
    ['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status'],
  ]);
  const vipSheet = new FakeSheet('Bread Subscriptions', [
    ['Name', 'Email', 'Status', 'Last Date Paid'],
  ]);
  const giftCardsSheet = new FakeSheet('Gift Cards', [
    ['Serial ID', 'Issue Date', 'Purchaser Name', 'Purchaser Contact', 'Recipient Name', 'Purchase Payment', 'Initial Value'],
    ['AB-011-7K4M', '12/18/2026', 'Hannah Park', 'hannah@example.com', '', 'Pending Payment', 25],
    ['AB-012-P9QX', '12/18/2026', 'Hannah Park', 'hannah@example.com', '', 'Pending Payment', 25],
  ]);
  const messages = [
    {
      id: 'gc-batch-50',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Hannah Park paid you $50.00',
      date: new Date('2026-12-18T14:00:00Z'),
      body: 'Hannah Park paid You\nAB-011-7K4M..AB-012-P9QX\nTransfer Date and Amount: + $50.00',
    },
  ];

  const ss = new FakeSpreadsheet([ordersSheet, vipSheet, giftCardsSheet]);
  const env = loadWatcherSandbox({ messages, spreadsheet: ss });
  const res = env.api.watchPaymentEmails();

  assert.equal(res.matched.length, 1);
  assert.equal(res.matched[0].match.matchType, 'Gift Card Batch Purchase');
  assert.equal(giftCardsSheet.rows[1][5], 'Paid (Venmo)');
  assert.equal(giftCardsSheet.rows[2][5], 'Paid (Venmo)');
});

test('payment_watcher matches regular ($16) and VIP ($5 / $9) 12/23 delivery orders automatically', () => {
  const ordersSheet = new FakeSheet('Orders', [
    ['Time Stamp', 'Name', 'Contact', 'Order Summary', 'Logistics Choice', 'Details', 'Subscription', 'Notes', 'Order Total', 'Payment Status'],
    ['12/18/2026 18:10:00', 'Alex Rivera', 'alex@example.com', '1x Country Bread - Large', 'Delivery - Wednesday 12/23 (+$5)', '123 Maple Ln, Clarksburg, MD 20871', 'No', '', '$16.00', 'Pending'],
    ['12/18/2026 18:12:00', 'Drew Sample', 'dsample@washingtonwaldorf.org', '1x Country Bread - Large (Large)', 'Delivery - Wednesday 12/23 (+$5)', '4800 Sangamore Rd, Bethesda, MD 20816', 'Yes (VIP)', '', 'VIP + $5.00', 'Paid (Pending $5.00)'],
    ['12/18/2026 18:15:00', 'Enrique Gallego', 'enriquegallegoros@gmail.com', '1x Multi-grain Sandwich Loaf (Large)', 'Delivery - Wednesday 12/23 (+$5)', '8001 Woodmont Ave, Bethesda, MD 20814', 'Yes (VIP)', '', 'VIP + $9.00', 'Paid (Pending $9.00)'],
  ]);
  const vipSheet = new FakeSheet('Bread Subscriptions', [
    ['Name', 'Email', 'Status', 'Last Date Paid'],
    ['Drew Sample', 'dsample@washingtonwaldorf.org', 'Active', '12/01/2026'],
    ['Enrique Gallego', 'enriquegallegoros@gmail.com', 'Active', '12/01/2026'],
  ]);
  const messages = [
    {
      id: 'deliv-reg-16',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Alex Rivera paid you $16.00',
      date: new Date('2026-12-18T19:00:00Z'),
      body: 'Alex Rivera paid You\nBread + delivery\nTransfer Date and Amount: + $16.00',
    },
    {
      id: 'deliv-vip-5',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Andrew Sample paid you $5.00',
      date: new Date('2026-12-18T19:05:00Z'),
      body: 'Andrew Sample paid You\n12/23 delivery\nTransfer Date and Amount: + $5.00',
    },
    {
      id: 'deliv-vip-9',
      from: 'Venmo <venmo@venmo.com>',
      subject: 'Enrique Gallego paid you $9.00',
      date: new Date('2026-12-18T19:10:00Z'),
      body: 'Enrique Gallego paid You\nMultigrain + delivery\nTransfer Date and Amount: + $9.00',
    },
  ];

  const aliasSheet = new FakeSheet('Payment Aliases', [
    ['Payer Name', 'Customer Email'],
    ['Andrew Sample', 'dsample@washingtonwaldorf.org'],
  ]);
  const ss = new FakeSpreadsheet([ordersSheet, vipSheet, aliasSheet]);
  const env = loadWatcherSandbox({ messages, spreadsheet: ss });
  const res = env.api.watchPaymentEmails();

  assert.equal(res.matched.length, 3);
  assert.equal(ordersSheet.rows[1][9], 'Paid');
  assert.equal(ordersSheet.rows[2][9], 'Paid');
  assert.equal(ordersSheet.rows[3][9], 'Paid');
});

test('Phase 5: GiftCards.gs looks up Next Bake Date by name (not B5) and payment_watcher has no hardcoded customer emails', () => {
  const gcSource = fs.readFileSync(path.join(__dirname, '..', 'scripts', 'gift_cards.gs'), 'utf8');
  assert.doesNotMatch(gcSource, /getRange\(\s*['"]B5['"]\s*\)/);
  const sandbox = { module: { exports: {} }, exports: {} };
  vm.runInNewContext(gcSource, sandbox, { filename: 'gift_cards.gs' });
  const gc = sandbox.module.exports;

  // Put Next Bake Date on row 8 (not B5) to verify name-based lookup
  const settingsSheet = new FakeSheet('Settings', [
    ['Setting Name', 'Value'],
    ['Store Status', 'Open'],
    ['Clarksburg Pickup Window', 'Sat 10AM'],
    ['WWS Pickup Window', 'Fri 4PM'],
    ['Something Else', 'Not a date'],
    ['DC Pickup Window', 'Sat 9AM'],
    ['8001 Woodmont Delivery', 'Fri 2PM'],
    ['Next Bake Date', '01/15/2027'],
  ]);
  assert.equal(gc._getSettingValue_(settingsSheet, 'Next Bake Date'), '01/15/2027');
  assert.equal(gc._getSettingValue_(settingsSheet, 'next bake date'), '01/15/2027');
  assert.equal(gc._getSettingValue_(settingsSheet, 'Missing Setting'), '');

  // Verify payment_watcher.gs has no hardcoded customer emails in DEFAULT_PAYMENT_ALIASES
  const pwSource = fs.readFileSync(path.join(__dirname, '..', 'scripts', 'payment_watcher.gs'), 'utf8');
  assert.match(pwSource, /const DEFAULT_PAYMENT_ALIASES\s*=\s*\{\s*\};/);
});



