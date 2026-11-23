"""Bounded controller-to-source-client capture frame; not release qualification."""
import hashlib
import json
from dataclasses import asdict

from export_packet import MAX_META, MAX_PACKET, decode, protocol_scope, read_exact, require

MAGIC = b'CFCAPTURE1\n'
FIELDS = {'schema','capture_scope','binding','facts','facts_hash','summary','summary_hash','manifests'}


def canonical(packet):
    require(type(packet) is dict and set(packet) == FIELDS)
    require(packet['schema'] == 'costflow.native_export_capture.v1')
    require(packet['capture_scope']==protocol_scope(packet['binding']['protocol']))
    raw = json.dumps(packet, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    require(0 < len(raw) <= MAX_PACKET)
    return raw


def packet_from_capture(captured, binding, *, scope='isolated_rehearsal'):
    require(scope==protocol_scope(binding['protocol']))
    require(set(captured) == {'project_facts','cost_summary'})
    manifests = {view: asdict(item[0]) for view,item in captured.items()}
    return {'schema':'costflow.native_export_capture.v1','capture_scope':scope,
            'binding':dict(binding),'facts':captured['project_facts'][1],
            'summary':captured['cost_summary'][1], 'manifests':manifests,
            'facts_hash':manifests['project_facts']['content_hash'],
            'summary_hash':manifests['cost_summary']['content_hash']}


def write_capture(writer, packet, binding):
    """Caller owns original stdout. No logging or alternate destination selected."""
    require(packet['binding'] == binding)
    raw = canonical(packet)
    digest = hashlib.sha256(raw).hexdigest()
    meta = json.dumps({'binding':binding,'packet_bytes':len(raw),'packet_sha256':digest},
                      sort_keys=True,separators=(',',':')).encode()
    require(0 < len(meta) <= MAX_META)
    writer.write(MAGIC + len(meta).to_bytes(4,'big') + meta + raw)
    writer.flush()
    return digest


def read_capture(reader, binding):
    """Consume only this frame; caller uses its deadline-bound reader."""
    require(read_exact(reader,len(MAGIC)) == MAGIC)
    size = int.from_bytes(read_exact(reader,4),'big')
    require(0 < size <= MAX_META)
    meta = decode(read_exact(reader,size))
    require(type(meta) is dict and set(meta) == {'binding','packet_bytes','packet_sha256'})
    require(meta['binding'] == binding)
    size = meta['packet_bytes']
    require(type(size) is int and 0 < size <= MAX_PACKET)
    raw = read_exact(reader,size)
    require(hashlib.sha256(raw).hexdigest() == meta['packet_sha256'])
    packet = decode(raw)
    require(packet['binding'] == binding and canonical(packet) == raw)
    # Semantic manifest/content validation is independently required before Qt.
    return packet, meta['packet_sha256']
