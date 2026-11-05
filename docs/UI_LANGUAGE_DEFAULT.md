# Device language and next-release chrome

The shared translator starts in English. The first startup of this policy
resets either a new device or an upgraded old default to English and records
`ui.language.default_policy=english-v1` in the existing device settings.
This is a device-only preference, not a business value or server permission.
Existing cloud-authority `ui.` settings protection remains in force.

After that one-time transition, an explicit Chinese/English choice is saved as
`ui_language` and is preserved across the login surface, main window, restart
and later version increments. The login toggle retranslates chrome and update
status without clearing login inputs or restarting authentication/update work.

The About panel uses the owner's exact bilingual introduction and the current
package version. Historical release metadata is retained internally.

Export menus expose current-page and selected-project Excel/CSV actions.
The all-project menu entries are absent; internal export services are retained
for their existing callers. Removing an entry does not broaden other exports.

Focused checks exercise real Qt controls, device SQLite reopen and the active
device-setting guard. Login/network authentication itself is unchanged and is
not claimed as a new live account acceptance result.
