# Disabled Inno consumer correction: controlled integration

This integration applies the accepted consumer correction from commit
`b65ff6514df77b6d080ae5a115c17207464b0213`, tree
`c0d5ab60e8f218652a693256646aa005ac97bd97`, to integration base
`5601b7d42c6f5f8d3b9477c33b6d899750bf1533`, tree
`2dc5606838e4c6b134936aca89b07a3a05ba2f1c`. It does not import the diagnostic
branch ancestry, diagnostic workflow or candidate tool binary. Future CLI
runner and tool-lock preparations are separate, unreviewed work.

## Consumer behavior

The shared reader selects `--timestamps utc` on Windows to reach the fixed
extractor's explicit close/flush path; Linux retains `none`. The retained
[source analysis](../disabled-consumer-flush-20261009/flush-path.static.json)
explains the Boost stream close flags and final output-buffer risk. This is
static evidence from the accepted preparation, not native execution here.
Windows UTC also preserves archive creation/access/write times on newly
extracted files; content inventories still check names, sizes and SHA-256,
not those metadata times.

Listing parsing validates the original components before joining valid slash
or backslash separators with `/`. It rejects traversal, drive/UNC/ADS paths,
reserved names, control/non-ASCII output, ambiguous separators, duplicates,
case/prefix collisions and file/directory collisions. Exact case-sensitive
coverage and sizes, existing caps, both complete disk readbacks and final
tool/installer byte rechecks remain required. See the retained
[listing analysis](../disabled-consumer-flush-20261009/listing-path-semantics.disabled.json).

## Exact integration scope

| File | Treatment |
| --- | --- |
| `scripts/read_inno_payload.py` | Exact bytes from the accepted commit. |
| `tests/test_read_inno_payload.py` | Exact bytes from the accepted commit; Windows platform/tool responses are controlled doubles. |
| `tests/test_cloud_full_setup.py` | Only the accepted backslash/CRLF fixture and three UTC extraction assertions. The base's committed pending-tool-lock test stays unchanged. |
| `tool-byte-locks-20261009/official-compiler-byte-readback.json` | Exact original fixture; historical byte inventory, not an activated compiler lock. |
| `native-listing-diagnosis-20261009/reused-linux-original-listing.txt` | Exact retained Linux listing; Windows-shape tests change only separators and line endings. |
| `disabled-consumer-flush-20261009/flush-path.static.json` | Exact accepted static analysis. |
| `disabled-consumer-flush-20261009/listing-path-semantics.disabled.json` | Exact accepted listing analysis. Its diagnostic path/hash describes the external preparation, which is not integrated here. |
| `consumer-integration-20261009/README.md` | This integration scope and operating boundary. |

The fixture and static-analysis files preserve their original provenance.
They do not rebind historical receipts or claim that all source-branch locks,
diagnostics or evidence have been copied. The compiler's current `members`
remain null and `ready` remains false. Both extractor locks and the compiler
lock retain the exact bytes from the integration base. Existing wrapper/full
Setup source-binding checkpoints remain unchanged; a checkpoint bound to the
old reader must reject its changed bytes until separately reviewed and rebound.
No authority, signing permission or tool qualification is enabled.

## Evidence boundary

Offline regression uses the existing bounded process runner and pytest
progress/JUnit mechanism. It exercises rejected listings before output
creation, Windows/Linux argument selection, pending-lock/runner refusal,
complete readback and drift failures, and shared full Setup consumer ordering.
The source-bound offline results are delivered in the task's Library evidence
packet; no prior preparation's test count is claimed for this integration.

Native run `38000991945` qualified fixed diagnostic tools at source
`4f4aec62417c92d3ef4c4030d32f13b666b32e11`, tree
`068069d9b108af4f72c6c6431a7aa186f4adfd4f`. It does not qualify this changed
consumer. Native Windows consumer execution, SetFileTime behavior/warnings,
the separately prepared bounded CLI runner and locked tool qualification,
full Setup, signing/custody, installation/upgrade and product acceptance remain
pending. No new Actions, native tool run, Setup execution or production access
is authorized or performed by this integration.
