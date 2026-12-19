/**
 * Aiara Bakery — Google Apps Script helper for your existing "🍞 Bakery Tools" menu.
 *
 * How to add this to your sheet:
 * 1. In "Aiara Bakery Orders", open Extensions -> Apps Script.
 * 2. Paste these functions into a new script file (e.g. BrevoAutomation.gs).
 * 3. Inside your existing onOpen() menu builder for "🍞 Bakery Tools", add:
 *      .addSeparator()
 *      .addItem('Draft Weekly Emails & Audit Lists', 'draftWeeklyEmailsNow')
 *      .addItem('Sync Subscribers & VIPs to Brevo', 'syncListsToBrevoNow')
 *      .addSeparator()
 *      .addItem('Check Payments Now (Venmo/Zelle)', 'checkPaymentsNow')
 *      .addItem('Preview Payments (Dry Run)', 'previewPaymentsDryRun')
 *      .addSeparator()
 *      .addItem('Preview VIP Auto-Orders (Dry Run)', 'previewVipAutoOrderDryRun')
 *      .addItem('Run VIP Auto-Orders Now', 'runVipAutoOrderNow')
 *      .addSeparator()
 *      .addSubMenu(
 *        ui.createMenu('🎁 Gift Cards')
 *          .addItem('Issue New Gift Card', 'issueGiftCardDialog')
 *          .addItem('Redeem Gift Card on Selected Order', 'redeemGiftCardOnSelectedOrder')
 *          .addItem('Check Gift Card Balance', 'checkGiftCardBalanceDialog')
 *          .addItem('Reverse / Refund Redemption', 'reverseGiftCardRedemptionDialog')
 *          .addItem('Void Gift Card', 'voidGiftCardDialog')
 *      )
 * 4. (Optional) To fire automatically the moment Settings!B5 (Next Bake Date) changes:
 *    In Apps Script -> Triggers (clock icon) -> Add Trigger:
 *      - Function: onNextBakeDateEdit
 *      - Event source: From spreadsheet
 *      - Event type: On edit
 * 5. (Optional, recommended for exact 9:00 PM ET year-round across EST/EDT):
 *    Add an Hourly time-driven trigger for `checkVipAutoOrder`.
 *    (It safely skips before 1 hour past deadline and runs at most once per bake.)
 * 6. (Optional) If you set CRON_SECRET in Vercel, paste the same secret below.
 */

const BAKERY_BASE_URL = 'https://aiarabakery.com';
const BAKERY_CRON_SECRET = ''; // Optional fallback; recommended: set CRON_SECRET in Project Settings -> Script Properties

function _getBakeryCronSecret_() {
  try {
    if (typeof PropertiesService !== 'undefined') {
      const prop = PropertiesService.getScriptProperties().getProperty('CRON_SECRET');
      if (prop && String(prop).trim()) return String(prop).trim();
    }
  } catch (e) {
    // Fall back to constant below if Script Properties are unavailable
  }
  return BAKERY_CRON_SECRET;
}

function _callBakeryTask_(path) {
  const options = {
    method: 'post',
    muteHttpExceptions: true,
    headers: {},
  };
  const secret = _getBakeryCronSecret_();
  if (secret) {
    options.headers['Authorization'] = 'Bearer ' + secret;
  }
  const resp = UrlFetchApp.fetch(BAKERY_BASE_URL + path, options);
  return {
    code: resp.getResponseCode(),
    body: resp.getContentText(),
  };
}

/**
 * Menu button: Syncs Sheets -> Brevo, runs Flag-First bot audit,
 * creates VIP & Regular Brevo drafts, and sends test emails to greg@aiarabakery.com.
 */
function draftWeeklyEmailsNow() {
  const ui = SpreadsheetApp.getUi();
  const res = _callBakeryTask_('/tasks/weekly-check?force=1');
  if (res.code === 200) {
    const data = JSON.parse(res.body);
    ui.alert(
      'Weekly Drafts Ready!',
      'Created ' + (data.campaigns ? data.campaigns.length : 0) +
      ' Brevo draft(s) for ' + data.next_bake_date +
      ' and emailed test previews + your Flag-First list audit (' +
      (data.flagged_count || 0) + ' flagged) to greg@aiarabakery.com.',
      ui.ButtonSet.OK
    );
  } else {
    ui.alert('Error (' + res.code + ')', res.body, ui.ButtonSet.OK);
  }
}

/**
 * Menu button: Syncs Subscribers (List 2) and Bread Subscriptions (List 3 Active / List 4 All) to Brevo.
 * Handy right after updating Active/Paused status in Bread Subscriptions.
 */
function syncListsToBrevoNow() {
  const ui = SpreadsheetApp.getUi();
  const res = _callBakeryTask_('/tasks/sync-lists');
  if (res.code === 200) {
    const data = JSON.parse(res.body);
    const sync = data.sync || {};
    ui.alert(
      'Brevo Lists Synced!',
      'Created: ' + (sync.created ? sync.created.length : 0) +
      '\nRemoved from Active VIP (List 3): ' + (sync.removed_from_vip ? sync.removed_from_vip.length : 0) +
      '\nBlacklisted skipped: ' + (sync.skipped_blacklisted ? sync.skipped_blacklisted.length : 0),
      ui.ButtonSet.OK
    );
  } else {
    ui.alert('Error (' + res.code + ')', res.body, ui.ButtonSet.OK);
  }
}

/**
 * Optional installable On-Edit trigger:
 * Fires when cell Settings!B5 (Next Bake Date) is updated and Store Status is Open.
 */
function onNextBakeDateEdit(e) {
  if (!e || !e.range) return;
  const sheet = e.range.getSheet();
  if (sheet.getName() !== 'Settings') return;
  // Check if the edited row's Setting Name in column A is "Next Bake Date"
  const settingName = String(sheet.getRange(e.range.getRow(), 1).getValue()).trim();
  if (settingName !== 'Next Bake Date') return;

  _callBakeryTask_('/tasks/weekly-check');
}

/**
 * Optional Hourly time-driven trigger:
 * Automatically places Last Loaf orders for Active VIPs at 1 hour past the ordering deadline
 * (runs at most once per Next Bake Date; safely skips before deadline + 1 hour).
 */
function checkVipAutoOrder() {
  _callBakeryTask_('/tasks/vip-auto-order');
}

/**
 * Menu button: Preview which Active VIPs would be auto-ordered (does NOT write orders or send emails).
 */
function previewVipAutoOrderDryRun() {
  const ui = SpreadsheetApp.getUi();
  const res = _callBakeryTask_('/tasks/vip-auto-order?force=1&dry_run=1');
  if (res.code === 200) {
    const data = JSON.parse(res.body);
    const lines = (data.auto_ordered || []).map(function(x) {
      return '- ' + x.name + ': ' + x.loaf + ' -> ' + x.logistics + ' (' + x.logistics_details + ')';
    });
    const skipped = (data.skipped_no_history || []).map(function(x) {
      return '- ' + x.name + ' (no Last Loaf on file)';
    });
    ui.alert(
      'VIP Auto-Order Dry Run (' + data.next_bake_date + ')',
      'Would auto-order (' + (data.auto_ordered_count || 0) + '):\n' +
      (lines.length ? lines.join('\n') : 'None') +
      '\n\nAlready ordered: ' + (data.already_ordered_count || 0) +
      (skipped.length ? '\n\nSkipped (no history):\n' + skipped.join('\n') : ''),
      ui.ButtonSet.OK
    );
  } else {
    ui.alert('Error (' + res.code + ')', res.body, ui.ButtonSet.OK);
  }
}

/**
 * Menu button: Immediately execute VIP Auto-Orders for Active VIPs who have not ordered yet.
 */
function runVipAutoOrderNow() {
  const ui = SpreadsheetApp.getUi();
  const confirm = ui.alert(
    'Run VIP Auto-Orders Now?',
    'This will auto-order Last Loaf and send confirmation emails to any Active VIP who has not ordered yet for this bake.',
    ui.ButtonSet.YES_NO
  );
  if (confirm !== ui.Button.YES) return;

  const res = _callBakeryTask_('/tasks/vip-auto-order?force=1&live=1');
  if (res.code === 200) {
    const data = JSON.parse(res.body);
    ui.alert(
      'VIP Auto-Orders Complete!',
      'Auto-ordered: ' + (data.auto_ordered_count || 0) +
      '\nAlready ordered: ' + (data.already_ordered_count || 0) +
      '\nSkipped (no Last Loaf): ' + (data.skipped_no_history ? data.skipped_no_history.length : 0),
      ui.ButtonSet.OK
    );
  } else {
    ui.alert('Error (' + res.code + ')', res.body, ui.ButtonSet.OK);
  }
}
