# Headless Browser Refresh

This document defines user-visible login and hidden/background refresh behavior
for Speed Lark, Payment Lark and Ramp downloads.

## Goal

Users should only see the browser when human login is required. After login
succeeds, automatic navigation, exporting, polling and downloading should happen
in a background or hidden browser context.

## Browser States

| State | User Visible | Purpose |
| --- | --- | --- |
| Login required | Yes | User completes Lark/Ramp login |
| Session validation | No | Check if stored session still works |
| Export/download | No | Automated source download |
| Failure recovery | Optional | Show only when re-login is required |

## Session Storage

Use local browser profile/session storage and/or OS keyring. Do not store Lark
or Ramp passwords in Supabase.

Sensitive data must not appear in logs:

- Cookies.
- Tokens.
- Passwords.
- One-time codes.

## Login Flow

1. User starts login or auto-refresh detects missing session.
2. Show browser login window.
3. User completes login.
4. Verify success.
5. Close visible browser.
6. Save local session state.
7. Continue download in hidden/headless context.

## Automatic Download Flow

1. Load saved session state.
2. Start hidden/headless browser.
3. Navigate to source.
4. Export/download required file.
5. Save artifact locally.
6. Close browser.
7. Run source ingestion.

## Degraded Mode

Some websites can block headless browsers. If headless mode fails:

1. Retry in hidden headed mode if supported.
2. If login is required, show login window.
3. After login, hide/close browser and continue.
4. If automated export remains blocked, show explicit error with retry action.

## User Notifications

Show concise notifications for:

- Login required.
- Download started.
- Download completed.
- Download failed.
- Source version imported.
- Manual edit conflict requires review.

Do not show internal browser navigation steps.

## Errors

Errors must be written to source refresh status:

- Session expired.
- Permission denied.
- Export button not found.
- Download timed out.
- File validation failed.
- Legacy analysis failed.
- Server preview/confirm failed; Ramp refresh always reports complete-form
  reconciliation rather than a user-selectable incremental mode.

## Tests Required

Tests should mock browser adapters and never hit real websites.

Required cases:

- Existing session, successful hidden download.
- Missing session, visible login then hidden download.
- Expired session.
- Headless blocked and degraded retry.
- Download failure leaves previous data unchanged.
- Logs do not include sensitive token-like values.
