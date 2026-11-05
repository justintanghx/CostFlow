# CostFlow 2.4.9 candidate

## Editing and preservation

The editing core is 9254d8149dece3f40ae793d020a2e66ec2850d4b.
It confirms uncertain committed operations through an authenticated read-only
receipt endpoint, preserves encrypted requests and new inputs across restart,
and permits bounded sequential submission without globally blocking unrelated
explicit edits. An absent receipt remains unknown: it is not automatically
cleared, replayed, rebased or marked successful. Real OCC conflicts stay visible.

Project-info and cost-summary custom columns now use the verified server's
declared schema. Column visibility grants no write capability; the verified
row's mutation descriptors still decide editability. Focused acceptance covers
the actual editable project master, profile, cost override and custom cell
routes through real Qt editors, HTTP, isolated PostgreSQL, worker publication,
an independent reader and a new GUI process. Backend fields absent from the
shipped grid are recorded separately; calculated summary amounts are not new
editing inputs. A physical second-computer acceptance is still outstanding.

## Budget and presentation

The selected shared increments come from d2329961, 60b7a60f, 343de450 and
f4c0f745, with only their required pure budget helpers. They preserve source
budget totals, prevent subtotal/footer values leaking into the prior cost code,
retain following coded fees and unknown details, and limit pending cost,
overrun and surplus calculations/display to levels one and two. Level three
shows blank, not zero; historical input remains stored but does not contribute
to those three results. Other financial metrics retain their own rules.

Financial facts are v16 and new report snapshots use schema7. There is no SQL
migration or permission grant in this candidate. Preserved source/manual data
must produce fresh derived projections before new services become ready.

## Language and exports

UI commit 7a3b07979b72090589661e3d6f4cca167568d68a installs the user's exact
bilingual About text with the actual package version, a login language toggle,
and one-time English defaults for new and upgraded devices. Later deliberate
language choices persist before and after login. Only the all-project export
menu options are removed; current and selected export routes remain available.

## Mixed readers and deployment

Released 2.4.8's normal runtime factory requests project_facts.v2. The existing
server conversion expands verified v16 facts into that older wire/display
contract; it does not relabel the financial schema. Read-only cross-release
checks use the complete clean f91e2c5 source, including a nonzero Payment
timeline. Direct old v3 readers reject the v16 internal schema.

Keep v2 negotiation and the existing minimum client version. Rehearse rebuilding
derived projections from preserved inputs, then coordinate the matching API and
worker within a bounded maintenance interval. Publish the desktop feed only
after signed assets, service readiness and remote byte verification pass. Do
not switch services first and leave stale v12 projections serving as v16.

Rollback must restore matching derived projections and API/worker together.
Keep writes paused if the switch fails; use the prior worker and preserved
inputs, not an old database restore over subsequent user writes. This rollback
regeneration requires rehearsal before it is called executable. Unknown client
requests and user data are never cleared as part of deployment.

These source and isolated-test results are not installation, production or
physical second-device acceptance. They do not reuse 2.4.8 or older Gate/build
receipts as proof for the new candidate.
