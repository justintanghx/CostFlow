import inspect
from decimal import Decimal as N
from types import SimpleNamespace as Row

def run(mod):
    select=mod.selected_business_amount_decimals
    params=inspect.signature(select).parameters
    assert list(params)==['selected_cells','all_rows','view_key','filter_scope']
    assert all(params[k].kind is inspect.Parameter.KEYWORD_ONLY for k in list(params)[1:])
    assert params['filter_scope'].default is None
    def row(i,**kw):
        return Row(row_id=i,**kw)
    a=row('a',source_key='s',record_key='r',raw_cells={'_canonical_row_id':'x'})
    b=row('b',source_key='s',record_key='r',raw_cells={'_canonical_row_id':'x'})
    g=row('g',is_group=True,cost_code_level=1,raw_cells={'cc_code':'01-00-0000'})
    h=row('h',is_group=True,cost_code_level=2,raw_cells={'cc_code':'01-10-0000'})
    def vals(items,key='flow',scope=None,allrows=None):
        return select(items,view_key=key,filter_scope=scope,all_rows=allrows if allrows is not None else [t[0] for t in items])
    class Poison:
        def __iter__(self):raise AssertionError('read unselected rows')
        def __len__(self):raise AssertionError('read unselected rows')
    tests=[
        lambda: vals([])==[],
        lambda: vals([(a,'x',0),(b,'y','-7.250000000000000001')])==[N(0),N('-7.250000000000000001')],
        lambda: vals([(a,str(i),v) for i,v in enumerate([' $1,234.50 ','—','NaN','Infinity','',None,'n/a','15%'])])==[N('1234.50'),N(15)],
        lambda: vals([(a,'flow_amount',6),(b,'flow_amount',6)])==[N(6),N(6)],
        lambda: vals([(a,'split_amount',8),(b,'split_amount',8)])==[N(8),N(8)],
        lambda: vals([(g,'budget',80),(h,'budget',15)],'payment')==[N(80),N(15)],
        lambda: all(vals([(b,'x',9),(a,'y',-1),(b,'z',2)],v,object())==[N(9),N(-1),N(2)] for v in ['flow','cost_code','metrics_building']),
        lambda: vals([(a,'flow_amount',3)],allrows=Poison())==[N(3)]]
    result=[]
    for f in tests:
        try:result.append(int(f()))
        except Exception:result.append(0)
    return result

