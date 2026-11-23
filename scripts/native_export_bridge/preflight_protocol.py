"""Duplex native-export readiness probe. No business or production operation."""
import io
import json
from datetime import UTC

from export_packet import decode, encode_return, protocol_scope, read_exact, read_return, require
from openpyxl import load_workbook

PROBE_MAGIC=b'CFPROBE1\n'
LIMIT=65536

def write_probe(out,binding):
    protocol_scope(binding['protocol'])
    raw=json.dumps(binding,sort_keys=True,separators=(',',':')).encode()
    require(0<len(raw)<=LIMIT)
    out.write(PROBE_MAGIC+len(raw).to_bytes(4,'big')+raw)
    out.flush()

def read_probe(stream):
    require(read_exact(stream,len(PROBE_MAGIC))==PROBE_MAGIC)
    size=int.from_bytes(read_exact(stream,4),'big')
    require(0<size<=LIMIT)
    b=decode(read_exact(stream,size))
    require(type(b) is dict and set(b)=={'nonce','client_source_hash','run_id','rebuild_id','candidate_image','org_id','project_id','protocol','deadline'})
    require(all(type(x) is str and 0<len(x)<=128 for x in b.values()))
    from datetime import datetime
    protocol_scope(b['protocol'])
    require(datetime.fromisoformat(b['deadline'])>datetime.now(UTC))
    return b

def verify_probe_bytes(raw,binding):
    require(0<len(raw)<=1024*1024)
    from zipfile import ZipFile
    with ZipFile(io.BytesIO(raw)) as z:
        require(len(z.infolist())<100 and sum(x.file_size for x in z.infolist())<8*1024*1024)
    w=load_workbook(io.BytesIO(raw),read_only=True,data_only=False,keep_links=False)
    try:
        require(w.sheetnames==['Native Export Probe'])
        s=w.worksheets[0]
        require(s.cell(2,1).value==binding['nonce'] and s.cell(2,2).value==binding['client_source_hash'])
    finally:
        w.close()

def preflight_exchange(out,deadline_input,binding):
    """Call under the existing lock BEFORE any staging/load/schema mutation.

    The supplied reader must enforce the overall deadline on every read. This
    probes an actual native Grid/XLSX roundtrip, not installed-client acceptance.
    It does not assert future capture/business readiness or authorize mutation.
    """
    write_probe(out,binding)
    raw=read_return(deadline_input,binding)
    verify_probe_bytes(raw,binding)
    return {'scope':'native_grid_duplex_probe_only','binding':binding}

def make_probe(root,binding):
    from export_packet import source_hash
    require(source_hash(root)==binding['client_source_hash'])
    from PyQt6.QtWidgets import QApplication

    from costflow.services.excel_workbook_export import export_views
    from costflow.views.grid import Grid, GridRow
    app=QApplication.instance() or QApplication([])
    g=Grid()
    keys=[c.key for c in g._model.columns()]
    try:
        g.set_rows([GridRow(row_id='probe',record_id=1,level=0,
            cells={keys[0]:binding['nonce'],keys[1]:binding['client_source_hash']})])
        snap=g.export_snapshot('Native Export Probe',language='en')
        raw=io.BytesIO()
        export_views([snap],raw)
        result=raw.getvalue()
        verify_probe_bytes(result,binding)
        require(source_hash(root)==binding['client_source_hash'])
        return encode_return(binding,result)
    finally:
        g.close()
        g.deleteLater()
        app.processEvents()
