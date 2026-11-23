"""Independent readback of the captured export with offline process guards."""
import hashlib
import json
import os
import platform
import socket
import subprocess
from copy import deepcopy
from decimal import Decimal
from importlib import import_module
from pathlib import Path

import pytest


def _install_offline_guards():
    # asyncio defines its subprocess classes against the genuine Popen type.
    import_module("asyncio")

    def prohibited(*args, **kwargs):
        raise RuntimeError("Network/subprocess disabled for offline verification")

    socket.socket.connect = prohibited
    subprocess.Popen = prohibited
    for check in (lambda: subprocess.Popen(["pip", "--version"]),
                  lambda: socket.socket().connect(("127.0.0.1", 1))):
        try:
            check()
        except RuntimeError:
            pass
        else:
            raise AssertionError("Isolation guard failed")

    platform.node = lambda: "isolated-offscreen-verification"
    platform.machine = lambda: "AMD64"
    from costflow.app import bootstrap

    bootstrap.install_requirements = lambda: None


_install_offline_guards()


class _FactsAdapter:
    supports_project_facts = True

    def __init__(self, bundle):
        self.bundle = bundle
        self.manifest_calls = 0
        self.snapshot_calls = 0
        self.offline = False
        self.user_id = INPUT["manifests"]["project_facts"]["scope"]["account_id"]
        self.preferences = {}
        self.sequence = 1

    def ensure_session_ready(self):
        from costflow.services.cloud_runtime import SessionReady

        return SessionReady(self.user_id, "session", True)

    def fetch_snapshot_manifest(self, scope):
        from costflow.services.cloud_runtime import SnapshotManifest
        from costflow.services.project_facts import project_facts_content_hash
        from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

        assert scope.view_key == "project_facts", "view display must not be fetched or cached separately"
        self.manifest_calls += 1
        if self.offline:
            raise ConnectionError("offline")
        return SnapshotManifest(scope=scope, revision=self.bundle["revision"],
                                content_hash=project_facts_content_hash(self.bundle), event_sequence=self.sequence,
                                total_count=len(self.bundle["leaves"]), state="ready",
                                presentation_contract_version=PRESENTATION_CONTRACT_VERSION, preferences=self.preferences)

    def fetch_snapshot(self, manifest):
        from costflow.services.cloud_runtime import SnapshotEnvelope

        self.snapshot_calls += 1
        return SnapshotEnvelope(manifest, deepcopy(self.bundle))




OUT = Path(os.environ["COSTFLOW_EXPORT_OUTPUT"])
SOURCE = Path(os.environ["COSTFLOW_EXPORT_INPUT"])
ROOT = Path(os.environ["COSTFLOW_EXPORT_CHECKOUT"])


def _read_bound_packet():
    from export_packet import source_hash, validate_packet

    packet = validate_packet(SOURCE)
    assert source_hash(ROOT) == packet["binding"]["client_source_hash"]
    return packet


INPUT = _read_bound_packet()


def test_captured_authoritative_export_entry(tmp_path,loaded_window,qapp,monkeypatch):
    from export_packet import source_hash
    from openpyxl import load_workbook

    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        SnapshotEnvelope,
        SnapshotManifest,
        VerifiedSnapshotStore,
    )
    from costflow.services.project_facts import project_facts_content_hash
    from tests.test_cloud_runtime import _Protector

    def no_network(*args,**kwargs): raise AssertionError('Network prohibited in captured export test')
    monkeypatch.setattr(socket.socket,'connect',no_network)
    packet=INPUT['facts']
    assert project_facts_content_hash(packet)==INPUT['facts_hash']
    from costflow.services.project_fact_snapshot import materialize_project_view
    authoritative_cost_code=materialize_project_view(packet,'cost_code',expected_hash=INPUT['facts_hash'],expected_org_id=packet['org_id'],expected_project_id='S0047')
    adapter=_FactsAdapter(packet)
    def manifest(scope):
        key=scope.view_key
        assert key in INPUT['manifests']
        raw=dict(INPUT['manifests'][key])
        bound=raw.pop('scope')
        assert bound['account_id']==scope.account_id and bound['project_id']==scope.project_id
        raw['missing_requirements']=tuple(raw.get('missing_requirements',()))
        return SnapshotManifest(scope=scope,**raw)
    adapter.fetch_snapshot_manifest=manifest
    adapter.fetch_snapshot=lambda m:SnapshotEnvelope(m,INPUT['summary'] if m.scope.view_key=='cost_summary' else INPUT['facts'])
    from costflow.services import error_guard
    monkeypatch.setattr(error_guard,'_log_dir',str(OUT/'logs'))
    runtime=HttpCloudRuntime(adapter,cache=VerifiedSnapshotStore(tmp_path/'facts.sqlite',protector=_Protector()),authorized_project_ids=('S0047',))
    win=loaded_window
    monkeypatch.setattr(win,'selected_sources',lambda:set())
    monkeypatch.setattr(win,'selected_statuses',lambda:set())
    monkeypatch.setattr(win._v2_undo_stack,'request_refresh',lambda:None)
    monkeypatch.setattr(win,'_v2_ensure_cloud_change_listener',lambda *_:None)
    win._v2_configure_cloud_runtime(runtime,account_id=adapter.user_id,org_id=packet['org_id'],project_id='S0047',authorized_project_ids=('S0047',),scope_factory=CloudScope)
    monkeypatch.setattr(win,'_V2_EXPORT_VIEWS',tuple(('grid',k,'view.'+k) for k in ('cost_summary','cost_summary_detail','cost_code')))
    from export_input_identity import export_project_names
    project_names=export_project_names(INPUT)
    monkeypatch.setattr(win,'_nav_project_names',lambda:dict(project_names))
    monkeypatch.setattr(win,'_v2_export_resolve_pids',lambda *args:['S0047'])
    monkeypatch.setattr(win,'_v2_pick_export_language',lambda:'en')
    monkeypatch.setattr(win,'_v2_export_pick_columns',lambda *args:{})
    import costflow.app.main_window as mw
    monkeypatch.setattr(mw.QFileDialog,'getExistingDirectory',lambda *args:str(OUT))
    messages=[]
    monkeypatch.setattr(mw.QMessageBox,'information',lambda *args:messages.append(('information',str(args[-1]))))
    monkeypatch.setattr(mw.QMessageBox,'warning',lambda *args:messages.append(('warning',str(args[-1]))))
    snapshots=[]
    membership=[]
    grid=win._v2_dyn_grid
    actual_snapshot=grid.export_snapshot
    def capture(*args,**kwargs):
        key=win._v2_view_mode.value
        rows=grid.grid_model().rows()
        if key=='cost_summary':
            (OUT/'summary-grid-rows.json').write_text(json.dumps([r.raw_cells for r in rows],default=str),encoding='utf8')
        if key=='cost_code':
            expected={r['values']['row_id']:r['values'] for r in authoritative_cost_code['rows'] if r['values'].get('row_id') in {x['row_id'] for x in packet['leaves']}}
            actual={r.raw_cells.get('row_id'):r.raw_cells for r in rows if r.raw_cells.get('row_id') in expected}
            (OUT/'membership-debug.json').write_text(json.dumps({'expected':list(expected),'actual':list(actual),'base_count':len(win._v2_base_grid_rows),'filters':repr(win._v2_grid_header_filters),'sorts':repr(win._v2_grid_header_sorts),'rows':[r.raw_cells for r in rows]},default=str),encoding='utf8')
            assert expected and set(actual)==set(expected)
            def amount(v):return Decimal(str(v).replace(',',''))
            assert sum((amount(r['split_amount']) for r in actual.values()),Decimal(0))==sum((amount(r['split_amount']) for r in expected.values()),Decimal(0))
            for rid in expected:
                assert amount(actual[rid]['split_amount'])==amount(expected[rid]['split_amount'])
                assert actual[rid].get('contract_ids')==expected[rid].get('contract_ids')
            membership.extend(sorted(actual))
        snap=actual_snapshot(*args,**kwargs)
        snapshots.append((key,snap))
        return snap
    monkeypatch.setattr(grid,'export_snapshot',capture)
    before=win._v2_export_capture_state()
    try:
        win._v2_on_toolbar_action('export.selected.xlsx',{})
        assert len(snapshots)==3, messages
        assert not any(k=='warning' for k,v in messages),messages
        assert win._v2_export_capture_state()==before
        files=list(OUT.glob('*.xlsx'))
        assert len(files)==1,messages
        from dataclasses import asdict
        expectation={'schema':'costflow.native_render_expectation.v1','binding':INPUT['binding'],
            'input_file_sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
            'sheets':[asdict(snap) for key,snap in snapshots]}
        (OUT/'rendered-expectation.json').write_text(json.dumps(expectation,ensure_ascii=False,indent=2),encoding='utf8')
        wb=load_workbook(files[0],data_only=False)
        checks=0
        details=[]
        for key,snap in snapshots:
            ws=wb[snap.name]
            merged={(r,c) for region in ws.merged_cells.ranges for r in range(region.min_row,region.max_row+1) for c in range(region.min_col,region.max_col+1) if (r,c)!=(region.min_row,region.min_col)}
            for ri,row in enumerate(snap.rows,2):
                for ci,cell in enumerate(row,1):
                    if (ri,ci) in merged:
                        continue
                    expected=cell.value if cell.value!='' else None
                    assert ws.cell(ri,ci).value==expected,(key,ri,ci,ws.cell(ri,ci).value,expected)
                    checks+=1
            details.append({'view':key,'sheet':snap.name,'rows':len(snap.rows),'columns':[c.key for c in snap.columns],'merges':len(ws.merged_cells.ranges)})
        wb.close()
        result={'status':'passed','entry':'_v2_on_toolbar_action(export.selected.xlsx) -> _v2_export_project_hierarchy -> synchronous authoritative runtime -> real Qt Grid.export_snapshot -> _v2_export_write_workbook -> openpyxl readback','boundary':'Offscreen source MainWindow, hash-bound captured transport and automated selection/directory dialogs; only three selected grid views. Not installed client, mouse click, live HTTP, budget/payment or full eleven-view export.','capture_binding':INPUT['binding'],'capture_scope':INPUT['capture_scope'],'input_file_sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),'facts_revision':packet['revision'],'facts_hash':project_facts_content_hash(packet),'workbook':str(files[0]),'sha256':hashlib.sha256(files[0].read_bytes()).hexdigest(),'included_leaves':len(membership),'included_amount':str(sum((Decimal(str(r['split_amount'])) for r in packet['leaves'] if r['row_id'] in membership),Decimal(0))),'membership':membership,'cell_readback_checks':checks,'views':details,'ui_state_restored':True,'messages':messages,'snapshot_calls':adapter.snapshot_calls}
        assert source_hash(ROOT)==INPUT['binding']['client_source_hash']
        result['project_names']=project_names
        result['summary_runtime_hash']=INPUT['summary_hash']
        result['summary_financial_readback']={}
        summary_spec=next(s for k,s in snapshots if k=='cost_summary')
        sw=load_workbook(files[0],data_only=False)
        summary_sheet=sw[summary_spec.name]
        from export_packet import FINANCIAL_KEYS
        keys=[c.key for c in summary_spec.columns]
        for key in FINANCIAL_KEYS:
            expected=Decimal(str(INPUT['summary']['rows'][0]['values'][key]))
            from verify_summary_bytes import financial_cell_value
            actual=financial_cell_value(key,summary_sheet.cell(2,keys.index(key)+1).value,INPUT['summary']['rows'][0]['values'][key])
            assert actual==expected,(key,actual,expected)
            result['summary_financial_readback'][key]=str(actual)
        sw.close()
        (OUT/'verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    finally:
        for worker in list(win.__dict__.get('_v2_cloud_workers',[])):
            worker.cancel()
            worker.wait(5000)


@pytest.fixture(scope='session')
def qapp():
    from PyQt6.QtWidgets import QApplication
    app=QApplication.instance() or QApplication([])
    yield app





