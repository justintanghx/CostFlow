"""Existing inert fixed Git transport fixture; no network or child processes."""
import datetime as dt
import copy
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
PUBLIC_BYTES = Path(os.environ.get("COSTFLOW_TEST_PUBLIC_BUNDLE", "/workspace/CostFlow-cloud-review-deliverables-20261012/closure-object-readbacks/public-tools-bbcbb30.original.zip"))
g = None  # The regression binds the original or corrected supplier explicitly.

class Fixture:
    def __init__(self, tmp):
        self.root = tmp / 'runner'; self.root.mkdir()
        self.owner = tmp / 'workspace' / 'source'; self.owner.mkdir(parents=True)
        self.start = dt.datetime(2026, 10, 12, 8, tzinfo=dt.UTC)
        self.t = 0
        self.raw = PUBLIC_BYTES.read_bytes()
        assert len(self.raw) == g.GIT_PUBLIC_BYTES and g.sha(self.raw) == g.GIT_PUBLIC_SHA256
        self.env = {'RUNNER_TEMP': str(self.root), 'BATCH_STARTED_UTC': self.start.isoformat(),
                    'FROZEN_PUBLIC_TOOL_BUNDLE_BYTES': str(g.GIT_PUBLIC_BYTES),
                    'FROZEN_PUBLIC_TOOL_BUNDLE_SHA256': g.GIT_PUBLIC_SHA256,
                    'COSTFLOW_SOURCE_READ_TOKEN': 'inert-source-token'}
        self.repo = {'id': g.GIT_PUBLIC_REPOSITORY_ID, 'full_name': g.GIT_PUBLIC_REPOSITORY, 'private': True}
        self.commit = {'sha': g.GIT_PUBLIC_COMMIT, 'tree': {'sha': g.GIT_PUBLIC_TREE}}
        self.item = {'type': 'file', 'path': g.GIT_PUBLIC_PATH, 'name': 'public-tools.zip', 'sha': g.GIT_PUBLIC_BLOB,
                     'size': g.GIT_PUBLIC_BYTES, 'git_url': g.GIT_PUBLIC_API + '/git/blobs/' + g.GIT_PUBLIC_BLOB}
        self.requests = []; self.closed = []; self.read_counts = []; self.contents_calls = 0
        self.status = 200; self.raw_length = True; self.delay = 0; self.drift = False
        self.http = SimpleNamespace(_bounded_io=self.bounded, _read=self.read, _close=self.close, HttpTransport=lambda: self)

    def clock(self): return self.t
    def now(self): return self.start + dt.timedelta(seconds=self.t)
    def bounded(self, fn, deadline, **kwargs):
        assert self.t < deadline
        return fn(min(30, deadline - self.t))
    def read(self, response, count, deadline):
        assert 0 < count <= 1024 * 1024 and self.t < deadline
        self.read_counts.append(count)
        return response.stream.read(count)
    def close(self, response):
        self.closed.append(response); return True
    def open(self, url, headers, timeout):
        assert url.startswith(g.GIT_PUBLIC_API) and timeout > 0
        assert headers['Authorization'] == 'Bearer inert-source-token'
        self.requests.append((url, dict(headers)))
        route = url[len(g.GIT_PUBLIC_API):]
        raw = False
        if route == '': body = json.dumps(self.repo).encode()
        elif route == '/git/commits/' + g.GIT_PUBLIC_COMMIT: body = json.dumps(self.commit).encode()
        elif route == '/contents/' + g.GIT_PUBLIC_PATH + '?ref=' + g.GIT_PUBLIC_COMMIT:
            self.contents_calls += 1
            item = copy.deepcopy(self.item)
            if self.drift and self.contents_calls == 2: item['sha'] = '0' * 40
            body = json.dumps(item).encode()
        elif route == '/git/blobs/' + g.GIT_PUBLIC_BLOB:
            body = self.raw; raw = True; self.t += self.delay
            assert headers['Accept'] == 'application/vnd.github.raw+json'
        else: raise AssertionError('Unpinned route or mutation')
        meta = {} if raw and not self.raw_length else {'Content-Length': str(len(body))}
        return SimpleNamespace(status=self.status if raw else 200, headers=meta, stream=io.BytesIO(body))

    def fetch(self):
        return g.git_public_tools(self.env, self.owner, self.http, transport=self, clock=self.clock, now=self.now)
