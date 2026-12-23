/**
 * Aiara Bakery — Physical Gift Certificate Registry & Redemption Tools
 *
 * Serial format: AB-001, AB-002, AB-003, ... (auto-increments from highest existing serial)
 * Tabs used (persistent, never reset/archived weekly):
 *   - "Gift Cards"     (A:M — H, I, K, L are self-expanding Row-1 BYROW formulas)
 *   - "Gift Card Log"  (A:L — append-only immutable audit ledger)
 *
 * Setup:
 *   1. In "Aiara Bakery Orders", open Extensions -> Apps Script.
 *   2. Create a new script file named GiftCards.gs and paste this file.
 *   3. In your onOpen() "🍞 Bakery Tools" menu, add a submenu:
 *        .addSubMenu(
 *          ui.createMenu('🎁 Gift Cards')
 *            .addItem('Issue New Gift Card', 'issueGiftCardDialog')
 *            .addItem('Redeem Gift Card on Selected Order', 'redeemGiftCardOnSelectedOrder')
 *            .addItem('Check Gift Card Balance', 'checkGiftCardBalanceDialog')
 *            .addItem('Reverse / Refund Redemption', 'reverseGiftCardRedemptionDialog')
 *            .addItem('Void Gift Card', 'voidGiftCardDialog')
 *        )
 */

const GC_REGISTRY_SHEET_NAME = 'Gift Cards';
const GC_LOG_SHEET_NAME = 'Gift Card Log';
const GC_SERIAL_PREFIX = 'AB-';
const GC_SERIAL_PAD = 3; // AB-001..AB-010 (legacy), AB-011-XXXX+ (suffixed)
const GC_SUFFIX_MIN_NUMBER = 11;
const GC_SUFFIX_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'; // No 0/O/1/I/L for easy handwriting
const GC_SUFFIX_LEN = 4;

function _generateSecuritySuffix_(len) {
  const n = len || GC_SUFFIX_LEN;
  let out = '';
  for (let i = 0; i < n; i++) {
    out += GC_SUFFIX_ALPHABET.charAt(Math.floor(Math.random() * GC_SUFFIX_ALPHABET.length));
  }
  return out;
}

function _formatGiftCardSerial_(num, suffix) {
  const base = GC_SERIAL_PREFIX + String(num).padStart(GC_SERIAL_PAD, '0');
  if (num >= GC_SUFFIX_MIN_NUMBER) {
    const code = suffix || _generateSecuritySuffix_(GC_SUFFIX_LEN);
    return base + '-' + code;
  }
  return base;
}

function _normalizeGiftCardSerial_(raw) {
  const cleaned = String(raw || '').trim().toUpperCase().replace(/\s+/g, '');
  if (!cleaned) return '';
  const mSuf = cleaned.match(/^AB-?(\d+)-([A-Z0-9]{3,6})$/);
  if (mSuf) {
    return GC_SERIAL_PREFIX + String(parseInt(mSuf[1], 10)).padStart(GC_SERIAL_PAD, '0') + '-' + mSuf[2];
  }
  const mLeg = cleaned.match(/^AB-?(\d+)$/);
  if (mLeg) {
    return GC_SERIAL_PREFIX + String(parseInt(mLeg[1], 10)).padStart(GC_SERIAL_PAD, '0');
  }
  return cleaned;
}

function _nextGiftCardSerial_(gcSheet, fixedSuffix) {
  const lastRow = gcSheet.getLastRow();
  let maxNum = 0;
  if (lastRow >= 2) {
    const vals = gcSheet.getRange(2, 1, lastRow - 1, 1).getValues();
    for (let i = 0; i < vals.length; i++) {
      const m = String(vals[i][0] || '').trim().match(/^AB-(\d+)/i);
      if (m) {
        const n = parseInt(m[1], 10);
        if (!isNaN(n) && n > maxNum) maxNum = n;
      }
    }
  }
  return _formatGiftCardSerial_(maxNum + 1, fixedSuffix);
}

/**
 * Find the first empty row in Column A (row >= 2) so Row-1 BYROW formulas in H, I, K, L stay untouched.
 */
function _findNextEmptyGiftCardRow_(gcSheet) {
  const lastRow = gcSheet.getLastRow();
  if (lastRow < 2) return 2;
  const colA = gcSheet.getRange(2, 1, lastRow - 1, 1).getValues();
  for (let i = 0; i < colA.length; i++) {
    if (!String(colA[i][0] || '').trim()) {
      return i + 2;
    }
  }
  return lastRow + 1;
}

function _findGiftCardBySerial_(gcSheet, serial) {
  const target = _normalizeGiftCardSerial_(serial);
  const values = gcSheet.getDataRange().getValues();
  // Columns: 0=Serial ID, 1=Issue Date, 2=Purchaser Name, 3=Purchaser Contact,
  // 4=Recipient Name, 5=Purchase Payment, 6=Initial Value, 7=Total Redeemed,
  // 8=Remaining Balance, 9=Manual Override, 10=Status, 11=Last Used Date, 12=Notes
  for (let i = 1; i < values.length; i++) {
    const row = values[i];
    const rowSerial = _normalizeGiftCardSerial_(row[0]);
    if (rowSerial && rowSerial === target) {
      return {
        rowNumber: i + 1,
        serialId: rowSerial,
        issueDate: row[1],
        purchaserName: String(row[2] || '').trim(),
        purchaserContact: String(row[3] || '').trim(),
        recipientName: String(row[4] || '').trim(),
        purchasePayment: String(row[5] || '').trim(),
        initialValue: Number(row[6] || 0),
        totalRedeemed: Number(row[7] || 0),
        remainingBalance: Number(row[8] || 0),
        manualOverride: String(row[9] || '').trim(),
        status: String(row[10] || '').trim(),
        lastUsedDate: String(row[11] || '').trim(),
        notes: String(row[12] || '').trim(),
      };
    }
  }
  return null;
}

function _parseCurrencyInput_(raw) {
  const cleaned = String(raw || '').replace(/[$,\s]/g, '');
  if (!/^\d+(?:\.\d{1,2})?$/.test(cleaned)) return null;
  const val = parseFloat(cleaned);
  return isNaN(val) ? null : Math.round(val * 100) / 100;
}

/**
 * Menu action: Issue a new physical gift certificate (starts at AB-001 and auto-increments).
 */
function issueGiftCardDialog() {
  const ui = SpreadsheetApp.getUi();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const gcSheet = ss.getSheetByName(GC_REGISTRY_SHEET_NAME);
  if (!gcSheet) {
    ui.alert('Missing Tab', 'Could not find the "' + GC_REGISTRY_SHEET_NAME + '" tab.', ui.ButtonSet.OK);
    return;
  }

  const purchaser = ui.prompt('Issue Gift Certificate (1/5)', 'Purchaser full name:', ui.ButtonSet.OK_CANCEL);
  if (purchaser.getSelectedButton() !== ui.Button.OK) return;

  const contact = ui.prompt('Issue Gift Certificate (2/5)', 'Purchaser email or phone:', ui.ButtonSet.OK_CANCEL);
  if (contact.getSelectedButton() !== ui.Button.OK) return;

  const recipient = ui.prompt('Issue Gift Certificate (3/5)', 'Recipient name (optional — leave blank if unknown):', ui.ButtonSet.OK_CANCEL);
  if (recipient.getSelectedButton() !== ui.Button.OK) return;

  const amountResp = ui.prompt('Issue Gift Certificate (4/5)', 'Initial dollar value (e.g. 50):', ui.ButtonSet.OK_CANCEL);
  if (amountResp.getSelectedButton() !== ui.Button.OK) return;
  const amount = _parseCurrencyInput_(amountResp.getResponseText());
  if (amount === null || amount <= 0) {
    ui.alert('Invalid Amount', 'Please enter a positive dollar amount like 25 or 50.', ui.ButtonSet.OK);
    return;
  }

  const payResp = ui.prompt(
    'Issue Gift Certificate (5/5)',
    'Purchase payment status:\nPaid (Venmo) | Paid (Zelle) | Paid (Cash) | Pending Payment | Comp\n(Leave blank for "Paid (Venmo)")',
    ui.ButtonSet.OK_CANCEL
  );
  if (payResp.getSelectedButton() !== ui.Button.OK) return;
  const purchasePayment = payResp.getResponseText().trim() || 'Paid (Venmo)';

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const serial = _nextGiftCardSerial_(gcSheet);
    const targetRow = _findNextEmptyGiftCardRow_(gcSheet);
    const today = Utilities.formatDate(new Date(), 'America/New_York', 'MM/dd/yyyy');

    // Write only A:G (columns H, I, K, L are calculated automatically by Row-1 BYROW formulas)
    gcSheet.getRange(targetRow, 1, 1, 7).setValues([[
      serial,
      today,
      purchaser.getResponseText().trim(),
      contact.getResponseText().trim(),
      recipient.getResponseText().trim(),
      purchasePayment,
      amount,
    ]]);

    ui.alert(
      'Gift Certificate Issued!',
      'Serial ID: ' + serial +
      '\nInitial Value: $' + amount.toFixed(2) +
      '\nPayment: ' + purchasePayment +
      '\n\nWrite "' + serial + '" on the physical certificate.',
      ui.ButtonSet.OK
    );
  } finally {
    lock.releaseLock();
  }
}

/**
 * Menu action: Select any order row on the "Orders" tab and apply a gift certificate to it.
 * Handles both full redemptions and partial / split-tender orders cleanly.
 */
function redeemGiftCardOnSelectedOrder() {
  const ui = SpreadsheetApp.getUi();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const activeSheet = ss.getActiveSheet();
  if (activeSheet.getName() !== 'Orders') {
    ui.alert('Select an Order Row', 'Please click on the order row in the "Orders" tab first, then run this tool again.', ui.ButtonSet.OK);
    return;
  }

  const rowNum = activeSheet.getActiveRange().getRow();
  if (rowNum < 2) {
    ui.alert('Select an Order Row', 'Please select a data row (row 2 or below) on the "Orders" tab.', ui.ButtonSet.OK);
    return;
  }

  const serialPrompt = ui.prompt('Redeem Gift Certificate', 'Enter Gift Certificate Serial ID (e.g. AB-001):', ui.ButtonSet.OK_CANCEL);
  if (serialPrompt.getSelectedButton() !== ui.Button.OK) return;
  const serial = _normalizeGiftCardSerial_(serialPrompt.getResponseText());
  if (!serial) return;

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const gcSheet = ss.getSheetByName(GC_REGISTRY_SHEET_NAME);
    const logSheet = ss.getSheetByName(GC_LOG_SHEET_NAME);
    const settingsSheet = ss.getSheetByName('Settings');
    if (!gcSheet || !logSheet) {
      ui.alert('Missing Tab', 'Make sure both "Gift Cards" and "Gift Card Log" tabs exist.', ui.ButtonSet.OK);
      return;
    }

    const card = _findGiftCardBySerial_(gcSheet, serial);
    if (!card) {
      ui.alert('Not Found', 'Gift certificate "' + serial + '" was not found on the Gift Cards tab.', ui.ButtonSet.OK);
      return;
    }
    if (!/^(Active|Partially Redeemed)$/i.test(card.status) || card.remainingBalance <= 0) {
      ui.alert(
        'Cannot Redeem',
        'Card ' + card.serialId + ' is "' + card.status + '" with $' + card.remainingBalance.toFixed(2) + ' remaining.',
        ui.ButtonSet.OK
      );
      return;
    }

    const ord = activeSheet.getRange(rowNum, 1, 1, 12).getValues()[0];
    const currentStatus = String(ord[9] || '').trim();
    const pendingMatch = currentStatus.match(/pending\s*\$([\d,]+(?:\.\d{1,2})?)/i);
    const amountOwed = pendingMatch
      ? _parseCurrencyInput_(pendingMatch[1])
      : _parseCurrencyInput_(ord[8]);

    if (amountOwed === null || amountOwed <= 0) {
      ui.alert('No Balance Due', 'Row ' + rowNum + ' does not have a valid dollar balance due (Order Total: "' + ord[8] + '", Status: "' + currentStatus + '").', ui.ButtonSet.OK);
      return;
    }

    const applied = Math.round(Math.min(amountOwed, card.remainingBalance) * 100) / 100;
    const remainder = Math.round((amountOwed - applied) * 100) / 100;
    const balanceAfter = Math.round((card.remainingBalance - applied) * 100) / 100;
    const bakeDate = _getSettingValue_(settingsSheet, 'Next Bake Date');
    const tsLabel = ord[0] instanceof Date
      ? Utilities.formatDate(ord[0], 'America/New_York', 'MM/dd/yyyy HH:mm:ss')
      : String(ord[0] || '');
    const orderRef = 'Orders!Row ' + rowNum + (tsLabel ? ' (' + tsLabel + ')' : '');

    const customerName = String(ord[1] || '').trim();
    logSheet.appendRow([
      new Date(),
      card.serialId,
      'Redemption',
      customerName,
      String(ord[2] || '').trim().toLowerCase(),
      applied,
      amountOwed,
      remainder,
      bakeDate,
      orderRef,
      balanceAfter,
      'Manual (Bakery Tools)',
    ]);

    // Auto-register recipient on first use if Recipient Name (Col E) was left blank at issuance
    if (!card.recipientName && customerName) {
      gcSheet.getRange(card.rowNumber, 5).setValue(customerName);
    }

    const prevGcRef = String(ord[11] || '').trim();
    const newGcRef = prevGcRef
      ? prevGcRef + ', ' + card.serialId + ' (-$' + applied.toFixed(2) + ')'
      : card.serialId + ' (-$' + applied.toFixed(2) + ')';

    if (remainder <= 0) {
      activeSheet.getRange(rowNum, 10).setValue('Paid (GC ' + card.serialId + ')');
      activeSheet.getRange(rowNum, 11).setValue(prevGcRef ? 'Gift Certificate (Multiple)' : 'Gift Certificate');
    } else {
      activeSheet.getRange(rowNum, 10).setValue('GC ' + card.serialId + ' -$' + applied.toFixed(2) + ' (Pending $' + remainder.toFixed(2) + ')');
      activeSheet.getRange(rowNum, 11).setValue('Gift Certificate + Venmo/Zelle');
    }
    activeSheet.getRange(rowNum, 12).setValue(newGcRef);

    ui.alert(
      'Gift Certificate Applied!',
      'Card: ' + card.serialId +
      '\nApplied to Order: $' + applied.toFixed(2) +
      '\nRemainder Due (Venmo/Zelle): $' + remainder.toFixed(2) +
      '\nCard Balance Remaining: $' + balanceAfter.toFixed(2),
      ui.ButtonSet.OK
    );
  } finally {
    lock.releaseLock();
  }
}

/**
 * Menu action: Quick lookup for remaining balance and details of any certificate.
 */
function checkGiftCardBalanceDialog() {
  const ui = SpreadsheetApp.getUi();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const gcSheet = ss.getSheetByName(GC_REGISTRY_SHEET_NAME);
  if (!gcSheet) return;

  const resp = ui.prompt('Check Gift Certificate Balance', 'Enter Serial ID (e.g. AB-001):', ui.ButtonSet.OK_CANCEL);
  if (resp.getSelectedButton() !== ui.Button.OK) return;

  const card = _findGiftCardBySerial_(gcSheet, resp.getResponseText());
  if (!card) {
    ui.alert('Not Found', 'No certificate found for "' + resp.getResponseText().trim() + '".', ui.ButtonSet.OK);
    return;
  }

  ui.alert(
    'Gift Certificate ' + card.serialId,
    'Status: ' + card.status +
    '\nRemaining Balance: $' + card.remainingBalance.toFixed(2) +
    '\nInitial Value: $' + card.initialValue.toFixed(2) +
    '\nTotal Redeemed: $' + card.totalRedeemed.toFixed(2) +
    '\nPurchaser: ' + (card.purchaserName || 'N/A') +
    (card.recipientName ? '\nRecipient: ' + card.recipientName : '') +
    (card.lastUsedDate ? '\nLast Used: ' + card.lastUsedDate : ''),
    ui.ButtonSet.OK
  );
}

/**
 * Menu action: Reverse/refund a redemption by appending a negative Reversal row (never deletes history).
 */
function reverseGiftCardRedemptionDialog() {
  const ui = SpreadsheetApp.getUi();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const gcSheet = ss.getSheetByName(GC_REGISTRY_SHEET_NAME);
  const logSheet = ss.getSheetByName(GC_LOG_SHEET_NAME);
  if (!gcSheet || !logSheet) return;

  const serialResp = ui.prompt('Reverse Gift Card Redemption (1/3)', 'Enter Serial ID (e.g. AB-001):', ui.ButtonSet.OK_CANCEL);
  if (serialResp.getSelectedButton() !== ui.Button.OK) return;
  const card = _findGiftCardBySerial_(gcSheet, serialResp.getResponseText());
  if (!card) {
    ui.alert('Not Found', 'Certificate not found.', ui.ButtonSet.OK);
    return;
  }

  const amtResp = ui.prompt('Reverse Gift Card Redemption (2/3)', 'Dollar amount to restore to ' + card.serialId + ' (e.g. 11.00):', ui.ButtonSet.OK_CANCEL);
  if (amtResp.getSelectedButton() !== ui.Button.OK) return;
  const restoreAmt = _parseCurrencyInput_(amtResp.getResponseText());
  if (restoreAmt === null || restoreAmt <= 0) {
    ui.alert('Invalid Amount', 'Enter a positive dollar amount to restore.', ui.ButtonSet.OK);
    return;
  }

  const reasonResp = ui.prompt('Reverse Gift Card Redemption (3/3)', 'Reason (e.g. Order canceled):', ui.ButtonSet.OK_CANCEL);
  if (reasonResp.getSelectedButton() !== ui.Button.OK) return;

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const newBal = Math.round((card.remainingBalance + restoreAmt) * 100) / 100;
    logSheet.appendRow([
      new Date(),
      card.serialId,
      'Reversal',
      card.recipientName || card.purchaserName,
      card.purchaserContact,
      -restoreAmt,
      0,
      0,
      '',
      'Manual Reversal',
      newBal,
      reasonResp.getResponseText().trim() || 'Order canceled / refunded',
    ]);
    ui.alert('Balance Restored', 'Restored $' + restoreAmt.toFixed(2) + ' to ' + card.serialId + '.\nNew Balance: $' + newBal.toFixed(2), ui.ButtonSet.OK);
  } finally {
    lock.releaseLock();
  }
}

/**
 * Menu action: Mark a gift certificate as Void (sets Manual Override in Col J).
 */
function voidGiftCardDialog() {
  const ui = SpreadsheetApp.getUi();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const gcSheet = ss.getSheetByName(GC_REGISTRY_SHEET_NAME);
  if (!gcSheet) return;

  const resp = ui.prompt('Void Gift Certificate', 'Enter Serial ID to void (e.g. AB-001):', ui.ButtonSet.OK_CANCEL);
  if (resp.getSelectedButton() !== ui.Button.OK) return;
  const card = _findGiftCardBySerial_(gcSheet, resp.getResponseText());
  if (!card) {
    ui.alert('Not Found', 'Certificate not found.', ui.ButtonSet.OK);
    return;
  }

  const confirm = ui.alert(
    'Confirm Void',
    'Void ' + card.serialId + ' (Remaining Balance: $' + card.remainingBalance.toFixed(2) + ')?',
    ui.ButtonSet.YES_NO
  );
  if (confirm !== ui.Button.YES) return;

  gcSheet.getRange(card.rowNumber, 10).setValue('Void');
  ui.alert('Certificate Voided', card.serialId + ' is now marked Void.', ui.ButtonSet.OK);
}

/**
 * Look up a setting value on the Settings tab by Setting Name (Col A) instead of a hardcoded cell row.
 */
function _getSettingValue_(settingsSheet, settingName) {
  if (!settingsSheet || !settingName) return '';
  const target = String(settingName).trim().toLowerCase();
  const range = settingsSheet.getDataRange();
  const values = typeof range.getDisplayValues === 'function' ? range.getDisplayValues() : range.getValues();
  for (let r = 0; r < values.length; r++) {
    const key = String(values[r][0] || '').trim().toLowerCase();
    if (key === target) {
      return String(values[r][1] || '').trim();
    }
  }
  return '';
}

// Export hooks for automated Node.js unit testing (ignored by Google Apps Script runtime)
if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    _formatGiftCardSerial_,
    _normalizeGiftCardSerial_,
    _nextGiftCardSerial_,
    _findNextEmptyGiftCardRow_,
    _findGiftCardBySerial_,
    _parseCurrencyInput_,
    _getSettingValue_,
  };
}
