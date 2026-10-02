from __future__ import annotations

import io
import tarfile

import pytest

from scripts import native_auth_artifacts as mod


def archive_with(name, *, kind=tarfile.REGTYPE, linkname=''):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w') as archive:
        row = tarfile.TarInfo(name)
        row.type = kind
        row.linkname = linkname
        row.size = 1 if kind == tarfile.REGTYPE else 0
        archive.addfile(row, io.BytesIO(b'x') if row.size else None)
    data.seek(0)
    return tarfile.open(fileobj=data)


@pytest.mark.parametrize('name,kind', [('../postgrest',tarfile.REGTYPE),
    ('/postgrest',tarfile.REGTYPE), ('postgrest',tarfile.SYMTYPE),
    ('postgrest',tarfile.LNKTYPE), ('postgrest',tarfile.CHRTYPE)])
def test_unsafe_archive_members_refused_before_extraction(name, kind):
    with archive_with(name, kind=kind) as archive:
        with pytest.raises(ValueError, match='archive:member_boundary'):
            mod.members(archive, 'postgrest')


def test_unverified_archive_creates_no_output(tmp_path):
    path = tmp_path / 'unverified.tar.xz'
    path.write_bytes(b'unverified')
    output = tmp_path / 'extracted'
    with pytest.raises(ValueError, match='archive:size'):
        mod.extract(path, 'postgrest', output)
    assert not output.exists()


def test_migration_member_count_is_required():
    with archive_with('auth') as archive:
        with pytest.raises(ValueError, match='archive:member_count'):
            mod.members(archive, 'gotrue')
