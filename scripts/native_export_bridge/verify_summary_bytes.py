"""Independent bounded XLSX financial check. Not full native-export qualification."""
import io
import zipfile
from decimal import Decimal, InvalidOperation

from export_packet import MAX_XLSX, digest, require
from openpyxl import load_workbook

HEADERS = {
 'summary_budget_amount':'Budget Amount','summary_dynamic_cost':'Dynamic Cost',
 'summary_incurred_cost':'Incurred Cost','summary_paid_amount':'Cumulative Paid',
 'summary_pending_cost':'Pending Cost','summary_remaining_payment':'Remaining Unpaid',
 'summary_budget_overrun':'Budget Overrun','summary_budget_surplus':'Budget Surplus',
}

def financial_cell_value(key, cell_value, authoritative):
    wanted=Decimal(str(authoritative))
    require(wanted.is_finite())
    # Original presenter._fmt_amount(0, zero_blank=True) is blank. Narrow to
    # the observed summary_pending_cost field; no missing authority fallback.
    if cell_value in (None, ''):
        require(key=='summary_pending_cost' and type(authoritative) in (int,float,Decimal) and wanted==0)
        return wanted
    require(type(cell_value) in (int,float,str))
    try:
        value=Decimal(str(cell_value).replace(',',''))
    except InvalidOperation:
        raise ValueError('Invalid financial cell') from None
    require(value.is_finite() and value==wanted)
    return value

def verify_summary_bytes(raw, summary):
    require(isinstance(raw,bytes) and 0<len(raw)<=MAX_XLSX)
    # Do not extract paths. Bound expansion and reject duplicate/encrypted ZIP entries.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members=archive.infolist()
        require(0<len(members)<=2048 and len({m.filename for m in members})==len(members))
        require(sum(m.file_size for m in members)<=16*1024*1024)
        require(all(not m.flag_bits & 1 and m.file_size<=8*1024*1024 for m in members))
        require('[Content_Types].xml' in archive.namelist())
    require(summary['state']=='ready' and len(summary['rows'])==1)
    expected=summary['rows'][0]['values']
    workbook=load_workbook(io.BytesIO(raw),read_only=True,data_only=False,keep_links=False)
    try:
        require(set(workbook.sheetnames)=={'Cost Summary','Cost Summary Details','Dynamic Cost'})
        sheet=workbook['Cost Summary']
        require(2<=sheet.max_row<=100 and 1<=sheet.max_column<=100)
        headers=[c.value for c in next(sheet.iter_rows(min_row=1,max_row=1))]
        require(headers.count('Project No.')==1)
        row=list(sheet.iter_rows(min_row=2,max_row=2))[0]
        require(row[headers.index('Project No.')].value==expected['summary_project_id'])
        observed={}
        for key,label in HEADERS.items():
            require(headers.count(label)==1)
            cell=row[headers.index(label)]
            require(cell.data_type!='f')
            value=financial_cell_value(key,cell.value,expected[key])
            observed[key]=str(value)
        return {'scope':'eight_summary_financial_cells_only_not_full_export',
                'xlsx_sha256':digest(raw),'project_id':expected['summary_project_id'],
                'financial_values':observed}
    finally:
        workbook.close()

