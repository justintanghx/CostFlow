"""Process-wide locks shared by the browser-automation / Excel-write workers.

These guard mutually exclusive operations across worker threads:

- ``EXCEL_WRITE_LOCK`` is retained for legacy workbook helpers that may still
  serialize Excel writes in maintenance tools.
- ``LARK_BROWSER_PROFILE_LOCK`` serializes use of the shared Chromium user-data
  profile so two Playwright sessions never open the same profile concurrently.

They live in their own module so every importer shares the *same* lock object
(a single canonical instance), regardless of import path.
"""

import threading

EXCEL_WRITE_LOCK = threading.Lock()
LARK_BROWSER_PROFILE_LOCK = threading.Lock()
