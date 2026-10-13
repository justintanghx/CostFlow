"""Frozen owner-v2 Windows metadata model reused for four QA reader regressions."""
import os
from pathlib import Path
from types import SimpleNamespace
import pytest
PATH_CTIME = 1791853446186472000
HANDLE_CTIME = 1791853446187463800

class WindowsMetadata:
    """Same real inert file; Windows creation-vs-change timestamps and optional drift."""
    name = 'nt'

    def __init__(self, monkeypatch, targets, change=None):
        self.targets = set(targets)
        self.change = change
        self.reads = {}
        self.fds = {}
        self.closed_checked = set()
        self.real_stat = Path.stat
        self.real_fstat = os.fstat
        monkeypatch.setattr(Path, 'stat', lambda path, **kwargs: self.path_stat(path, **kwargs))

    def __getattr__(self, name):
        return getattr(os, name)

    def row(self, value, ctime):
        fields = {key:getattr(value,key) for key in dir(value) if key.startswith('st_')}
        fields.update(st_ctime_ns=ctime, st_birthtime_ns=PATH_CTIME, st_file_attributes=0)
        return SimpleNamespace(**fields)

    def path_stat(self, path, **kwargs):
        value = self.real_stat(path, **kwargs)
        if path not in self.targets:
            return value
        row = self.row(value, PATH_CTIME)
        if self.reads.get(path, 0) >= 2:
            with pytest.raises(OSError):
                self.real_fstat(self.fds[path])  # Post-read path checks must occur after close.
            self.closed_checked.add(path)
            if self.change and self.change[0] == 'path':
                key = self.change[1]
                setattr(row, key, getattr(row, key)+1)
        return row

    def fstat(self, fd):
        value = self.real_fstat(fd)
        path = Path(os.readlink(f'/proc/self/fd/{fd}'))
        if path not in self.targets:
            return value
        row = self.row(value, HANDLE_CTIME)
        if value.st_size:  # Initial exclusive writer sample precedes writing the ZIP.
            self.reads[path] = self.reads.get(path, 0)+1
            self.fds[path] = fd
            if self.reads[path] == 2 and self.change and self.change[0] == 'handle':
                key = self.change[1]
                setattr(row, key, getattr(row, key)+1)
        return row
