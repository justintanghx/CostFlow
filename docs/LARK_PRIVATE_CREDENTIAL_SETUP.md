# Private configuration of the existing Lark app secret

This step is performed manually by the owner in the already trusted Lark console
and SSH terminal. No secret belongs in chat, a screenshot, source, an attachment,
a command argument or a receipt. The app is the existing assistant
`cli_aa87c1d0d1355ed4`; do not create an app or rotate its credential for this task.

1. In the existing Lark developer console, open that app's credentials page.
   Privately verify/reuse its stored App Secret, or copy it yourself there.
2. In the SSH terminal already used for `costflow-prod`, open the existing protected
   server configuration with `sudoedit /home/ubuntu/supabase/docker/.env`.
   Leave every unrelated setting intact. Add or update only `LARK_APP_SECRET`.
   Paste the value directly in that editor, using dotenv single quotes if needed.
   Do not paste it into a shell command or into this conversation. If an existing
   operated secret injector already owns this field, update it there instead.
3. Save and close the editor. The existing file must remain owned by ubuntu with
   mode600. Clear the clipboard yourself after pasting. No app restart is needed
   merely to stage this input.
4. Tell the release operator only that the private field is ready. Verification
   checks the key's presence and file metadata, without printing its value or the
   expanded Compose/container environment. The backend later consumes the field
   for code exchange and Tenant-token proof through the reviewed Compose overlay.

This preparation does not authorize a migration, deployment, flag change or
redirect registration. Those actions use the separately reviewed release plan
after the immutable candidate and rollback evidence are accepted. Keep desktop
and server Lark flags off until that process reaches their enablement steps.
