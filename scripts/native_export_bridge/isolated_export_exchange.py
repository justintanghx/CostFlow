"""Isolated original-pipe bridge adapter, deliberately not production facade.

No contract_native_export_* schemas are emitted. Publication linkage and owner
qualification must be independently closed before a production facade exists.
"""
import copy
import hashlib
import json

from export_capture_protocol import packet_from_capture, write_capture
from export_packet import ISOLATED_PROTOCOL, read_return, require, source_hash
from preflight_protocol import preflight_exchange
from verify_rendered_bytes import verify_qualified_render_bytes


def object_hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        separators=(',',':'),allow_nan=False).encode()).hexdigest()


class IsolatedExportExchange:
    def __init__(self, io, owner, *, writer, binding, client_root, reference, reference_sha256):
        require(io.plan['io']['scope'] == 'isolated_rehearsal')
        require(binding['protocol']==ISOLATED_PROTOCOL)
        require(object_hash(reference) == reference_sha256)
        self.io,self.owner,self.writer = io,owner,writer
        self.binding=copy.deepcopy(binding)
        self.root=client_root
        self.reference=copy.deepcopy(reference)
        self.reference_hash=reference_sha256
        self.phase='new'
        self.packet=None
        self.packet_hash=None

    def _guard(self):
        self.io.guard(self.owner)
        require(self.binding['protocol']==ISOLATED_PROTOCOL)
        require(self.io.plan['io']['scope'] == 'isolated_rehearsal')
        require(self.io.clock() < self.io.deadline)
        require(self.binding['deadline'] == self.io.deadline.isoformat())
        require(self.binding['candidate_image'] == self.io.plan['candidate_image'])
        require(source_hash(self.root) == self.binding['client_source_hash'])
        require(object_hash(self.reference) == self.reference_hash)

    def preflight(self):
        self._guard()
        require(self.phase=='new')
        require(self.io.contract_input_phase=='preflight')
        proof=preflight_exchange(self.writer,self.io.input_stream,self.binding)
        self.phase='probed'
        return proof

    def revalidate(self, saved_binding):
        self._guard()
        require(self.phase=='probed' and saved_binding==self.binding)
        # Deliberately no stream read or second probe.
        return {'scope':'isolated_probe_revalidated_not_qualification','binding':copy.deepcopy(self.binding)}

    def send_capture(self, captured):
        self._guard()
        require(self.phase=='probed')
        require(self.io.contract_input_phase=='export')
        self.packet=packet_from_capture(captured,self.binding,scope='isolated_rehearsal')
        self.packet_hash=write_capture(self.writer,self.packet,self.binding)
        self.phase='capture_sent'
        return self.packet_hash

    def verify_bytes_and_eof(self):
        self._guard()
        require(self.phase=='capture_sent')
        raw=read_return(self.io.input_stream,self.binding)
        result=verify_qualified_render_bytes(raw,self.packet,self.reference,
            expected_binding=self.binding,expected_input_hash=self.packet_hash)
        self._guard()
        self.io.finish_contract_input(self.owner)
        self.phase='complete'
        return {**result,'scope':'isolated_complete_pipe_and_artifact_not_publication_qualification',
                'reference_sha256':self.reference_hash}

