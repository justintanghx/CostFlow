"""Independent full XLSX cell/layout readback against a separately trusted render.
The expectation must be bound by the execution owner, NEVER accepted merely
because it accompanied an untrusted workbook response. This module does not
claim to rederive Qt presentation or confer production release approval.
"""
import io
import json

from export_packet import digest, require
from openpyxl import load_workbook
from verify_summary_bytes import verify_summary_bytes


def verify_rendered_bytes(raw,expectation,*,expected_binding,expected_input_hash,summary):
    require(expectation['schema']=='costflow.native_render_expectation.v1')
    require(expectation['binding']==expected_binding and expectation['input_file_sha256']==expected_input_hash)
    verify_summary_bytes(raw,summary)  # ZIP expansion/dimensions and independent financial source check.
    w=load_workbook(io.BytesIO(raw),data_only=False,keep_links=False)
    count=0
    try:
        sheets=expectation['sheets']
        require(w.sheetnames==[s['name'] for s in sheets] and len(sheets)==3)
        for expected in sheets:
            ws=w[expected['name']]
            columns=expected['columns']
            rows=expected['rows']
            require(ws.max_column==len(columns) and ws.max_row==len(rows)+1)
            require([c.value for c in ws[1]]==[c['label'] for c in columns])
            from openpyxl.utils import get_column_letter
            wanted={f'{get_column_letter(c1+1)}{r1+2}:{get_column_letter(c2+1)}{r2+2}' for r1,c1,r2,c2 in expected['merges']}
            require({str(r) for r in ws.merged_cells.ranges}==wanted)
            covered={(r,c) for region in ws.merged_cells.ranges for r in range(region.min_row,region.max_row+1)
                for c in range(region.min_col,region.max_col+1) if (r,c)!=(region.min_row,region.min_col)}
            for ri,row in enumerate(rows,2):
                require(len(row)==len(columns))
                for ci,cell in enumerate(row,1):
                    actual=ws.cell(ri,ci)
                    if (ri,ci) in covered:
                        require(actual.value is None)
                        continue
                    value=None if cell['value']=='' else cell['value']
                    require(actual.value==value)
                    link=actual.hyperlink.target if actual.hyperlink else None
                    require(link==cell.get('hyperlink'))
                    count+=1
        canonical=json.dumps(expectation,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
        return {'scope':'full_recorded_render_cells_and_merges_not_independent_Qt_derivation',
            'binding':expected_binding,'input_file_sha256':expected_input_hash,
            'xlsx_sha256':digest(raw),'readback_content_hash':digest(canonical),'cell_checks':count}
    finally:
        w.close()

def verify_qualified_render_bytes(raw,packet,qualified_render,*,expected_binding,expected_input_hash):
    """Use an OWNER-LOADED hash-bound reference, never a caller-provided one.

    Recompute full authoritative render-input identity first. The frozen sheets
    are presentation expectations, not a reused XLSX. The returned bytes must
    come from the current nonce-bound export response, verified by the caller.
    """
    from export_input_identity import require_qualified_input
    require(qualified_render['schema']=='costflow.native_export_qualified_render.v1')
    require(packet['binding']==expected_binding)
    identity=require_qualified_input(packet,qualified_render['input_identity'],
        client_source_hash=expected_binding['client_source_hash'])
    expectation={'schema':'costflow.native_render_expectation.v1','binding':expected_binding,
        'input_file_sha256':expected_input_hash,'sheets':qualified_render['sheets']}
    result=verify_rendered_bytes(raw,expectation,expected_binding=expected_binding,
        expected_input_hash=expected_input_hash,summary=packet['summary'])
    result['normalized_input_sha256']=identity
    result['scope']='current_artifact_against_owner_bound_full_render_expectation'
    return result
