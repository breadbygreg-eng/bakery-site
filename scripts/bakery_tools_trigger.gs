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
 * 4. (Optional) To fire automatically the moment Settings!B5 (Next Bake Date) changes:
 *    In Apps Script -> Triggers (clock icon) -> Add Trigger:
 *      - Function: onNextBakeDateEdit
 *      - Event source: From spreadsheet
 *      - Event type: On edit
 * 5. (Optional) If you set CRON_SECRET in Vercel, paste the same secret below.
 */

const BAKERY_BASE_URL = 'https://aiarabakery.com';
const BAKERY_CRON_SECRET = ''; // Optional: match CRON_SECRET env var in Vercel if set

function _callBakeryTask_(path) {
  const options = {
    method: 'post',
    muteHttpExceptions: true,
    headers: {},
  };
  if (BAKERY_CRON_SECRET) {
    options.headers['Authorization'] = 'Bearer ' + BAKERY_CRON_SECRET;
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
