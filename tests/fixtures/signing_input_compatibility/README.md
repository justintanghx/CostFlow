# Public ZIP writer compatibility samples

These small fixtures exercise the real writers independently of Windows builds,
signing or CI. No input application, signing tool, private key or trust operation
is performed. [provenance.json](provenance.json) pins their bytes and origins.

- `official-windows-upload.zip` is the exact 3,232-byte public receipt artifact
  from [run 37173361915](https://github.com/justintanghx/CostFlow/actions/runs/37173361915),
  produced on Windows by pinned upload action `b7c566a7…`. It contains only the
  already archived public negative receipt. Its actual member uses creator 3,
  `external_attr=0x81b60020`, STORED compression and a data descriptor.
- `frozen-producer-official-wrapper.zip` contains three public synthetic payload
  files and the existing synthetic source/evidence fixture. The exact frozen
  `make_transport` function at `550d14fb…` writes the inner ZIP with Python
  3.13.7 `write/writestr`, followed by its real inventory/CRC/hash checks.
  Windows creator metadata is simulated on Linux; regular files use `0o666`.
  This produces creator 0, ordinary-file mode `0x81b60000`, and permission-only
  XML metadata `0x01800000`. The outer writer is the original upload action's
  compiled archiver module, with its startup entry changed only to export that
  module. It receives explicit public mode `0o666` and compression level 0;
  it performs no GitHub action startup or upload. The complete consumer then
  passes the existing source, inventory, owned PE and packaged-tree readbacks.

The tests also execute the immutable producer's writer AST directly in both
creator modes. These samples do not prove the original 196-MB product's inner
members pass, and do not qualify native Windows production bytes.

The precise official upload [compiled source](https://github.com/actions/upload-artifact/blob/b7c566a772e6b6bfb58ed0dc250532a479d7789f/dist/upload/index.js)
uses archiver 7.0.1 / zip-stream 6.0.1 / compress-commons 6.0.2 from its
[lockfile](https://github.com/actions/upload-artifact/blob/b7c566a772e6b6bfb58ed0dc250532a479d7789f/package-lock.json).
The pinned [download action](https://github.com/actions/download-artifact/blob/3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c/src/download-artifact.ts)
with `skip-decompress` saves the outer bytes without generating new ZIP metadata.
[CPython 3.13.7](https://github.com/python/cpython/blob/v3.13.7/Lib/zipfile/__init__.py)
sets Windows creator 0 but permits both full file modes and permission-only
metadata. ZIP creator/attribute meanings are defined in
[PKWARE APPNOTE §4.4.2 and §4.4.15](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT).
The consumer supports these actual producer formats, rather than every ZIP
creator or every Windows attribute combination.
