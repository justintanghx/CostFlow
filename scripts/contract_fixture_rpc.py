"""Owned-fixture-only stdio driver, with no host port or Docker socket mount.

The Windows owner runs the real executor and target checks. A restricted client
container maintains actual PostgreSQL sessions on the internal fixture network.
This module renders the client; importing it never creates resources or connects.
"""
from __future__ import annotations

import hashlib
import json
import queue
import threading
from types import SimpleNamespace


def render_client(allowed_sql, ledger_records):
    allowed = sorted(hashlib.sha256(sql.encode()).hexdigest() for sql in allowed_sql)
    source = r'''import hashlib,json,sys
import psycopg
from psycopg.rows import dict_row
ALLOWED=ALLOWED_LITERAL
LEDGER_RECORDS=RECORDS_LITERAL
host,dbname=sys.argv[1:]
assert dbname=='contract_schema_fixture'
connections={name:psycopg.connect(host=host,port=5432,dbname=dbname,user=user,
    connect_timeout=5,autocommit=True,row_factory=dict_row,application_name='contract-owned-fixture')
    for name,user in [('maintenance','postgres'),('runtime','costflow_business')]}
def infos():
    return {name:{'host':c.info.host,'port':c.info.port,'dbname':c.info.dbname,
                  'transaction_status':int(c.info.transaction_status)} for name,c in connections.items()}
print(json.dumps({'event':'connected','info':infos()}),flush=True)
for line in sys.stdin:
    request=json.loads(line);cid=request['connection'];op=request['op']
    try:
        if op=='close':
            for c in connections.values():c.close()
            print(json.dumps({'closed':True}),flush=True);break
        if op=='open_wrong_database':
            assert cid=='maintenance'
            for name,user in [('wrong_maintenance','postgres'),('wrong_runtime','costflow_business')]:
                assert name not in connections
                connections[name]=psycopg.connect(host=host,port=5432,dbname='postgres',user=user,
                    connect_timeout=5,autocommit=True,row_factory=dict_row)
            print(json.dumps({'rows':[],'info':infos()}),flush=True);continue
        c=connections[cid]
        if op in ('begin','commit','rollback'):
            c.execute(op.upper());rows=[]
        elif op=='execute':
            sql=request['sql'];params=request.get('params')
            assert hashlib.sha256(sql.encode()).hexdigest() in ALLOWED
            if params is not None:assert params in LEDGER_RECORDS
            cursor=c.execute(sql,params)
            rows=cursor.fetchall() if cursor.description else []
        else:raise ValueError('unsupported fixture operation')
        print(json.dumps({'rows':rows,'info':infos()}),flush=True)
    except Exception as exc:
        print(json.dumps({'error':type(exc).__name__,'sqlstate':getattr(exc,'sqlstate',None),
                          'info':infos()}),flush=True)
'''
    return source.replace('ALLOWED_LITERAL', repr(allowed)).replace('RECORDS_LITERAL', repr(ledger_records))


class FixtureRPC:
    """Bounded existing process pipes, not a network or connection launcher."""
    def __init__(self, process, remaining=None):
        self.remaining = remaining or (lambda maximum: maximum)
        self.process = process
        self.messages = queue.Queue()
        self.trace = []
        self.uncertain = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        hello = self._next()
        if hello.get('event') != 'connected':
            raise RuntimeError('Fixture client did not establish its bounded sessions')
        self.info = hello['info']

    def _read(self):
        for line in self.process.stdout:
            if len(line) > 1024 * 1024:
                self.messages.put({'error': 'FixtureOutputLimit'})
                return
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                self.messages.put({'error': 'InvalidFixtureOutput'})
                return
        self.messages.put({'error': 'FixturePipeClosed'})

    def _next(self):
        try:
            return self.messages.get(timeout=self.remaining(35))
        except (queue.Empty, TimeoutError):
            self.uncertain = True
            raise TimeoutError('Fixture response unknown; do not retry') from None

    def request(self, connection, op, **kwargs):
        if self.uncertain:
            raise RuntimeError('Unknown fixture response forbids further commands')
        self.process.stdin.write(json.dumps(dict(connection=connection, op=op, **kwargs)) + '\n')
        self.process.stdin.flush()
        reply = self._next()
        self.trace.append(dict(connection=connection, op=op, error=reply.get('error'),
                               sql_sha256=hashlib.sha256(kwargs.get('sql', '').encode()).hexdigest()))
        if 'info' in reply:
            self.info = reply['info']
        if 'error' in reply:
            if reply['error'] in {'FixturePipeClosed', 'InvalidFixtureOutput', 'FixtureOutputLimit'}:
                self.uncertain = True
            raise RuntimeError('Bounded fixture operation failed: ' + reply['error'])
        return reply.get('rows', [])

    def connection(self, name):
        return FixtureConnection(self, name)


class FixtureConnection:
    def __init__(self, rpc, name):
        self.rpc, self.name = rpc, name

    @property
    def info(self):
        return SimpleNamespace(**self.rpc.info[self.name])

    def transaction(self):
        return self

    def __enter__(self):
        if self.info.transaction_status != 0:
            raise RuntimeError('Nested fixture transaction forbidden')
        self.rpc.request(self.name, 'begin')
        return self

    def __exit__(self, kind, value, traceback):
        if not self.rpc.uncertain:
            self.rpc.request(self.name, 'rollback' if kind else 'commit')

    def execute(self, sql, params=None):
        rows = self.rpc.request(self.name, 'execute', sql=sql, params=params)
        return SimpleNamespace(fetchone=lambda: rows[0] if rows else None,
                               fetchall=lambda: rows)
