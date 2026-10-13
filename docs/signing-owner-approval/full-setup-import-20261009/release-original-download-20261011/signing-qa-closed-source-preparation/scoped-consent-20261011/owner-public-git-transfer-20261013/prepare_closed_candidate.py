"""Build the docs-only owner transport diff from the hash-verified transferred source."""
import difflib
import hashlib
from pathlib import Path

import yaml

HERE = Path(__file__).parent
ORIGINAL = HERE / 'original/cloud-derived-package-owner.disabled.yml'
CANDIDATE = HERE / 'candidate/cloud-derived-package-owner.disabled.yml'
FRAGMENT = HERE / 'candidate/owner-public-git.steps.yml'
ORIGINAL_SHA = '7161254f7b39177f9d2c3763edf1368247ccc6b753e19701f1f72948642a1e5e'
STAGING_PREFIX = ("$ErrorActionPreference = 'Stop'\n"
                  "if (-not $env:OWNER_VERIFIED_PYTHON) { throw 'OWNER_EXISTING_VERIFIED_PYTHON_BINDING_PENDING' }\n"
                  "$source = @'\n")
STAGING_SUFFIX = ("'@\n& $env:OWNER_VERIFIED_PYTHON -I -B -c $source\n"
                  "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n")


class LiteralDumper(yaml.SafeDumper):
    pass


def string(dumper, value):
    return dumper.represent_scalar('tag:yaml.org,2002:str', value, style='|' if '\n' in value else None)


LiteralDumper.add_representer(str, string)


def build():
    original = ORIGINAL.read_bytes()
    assert len(original) == 19670 and hashlib.sha256(original).hexdigest() == ORIGINAL_SHA
    text = original.decode('utf-8')
    text = text.replace("      FROZEN_PUBLIC_TOOL_RUN_ID: ''\n      FROZEN_PUBLIC_TOOL_ARTIFACT_NAME: ''\n", '', 1)
    text = text.replace("      FROZEN_PUBLIC_TOOL_BUNDLE_SHA256: ''\n      FROZEN_PUBLIC_TOOL_BUNDLE_BYTES: ''\n",
                        "      FROZEN_PUBLIC_TOOL_BUNDLE_SHA256: '5c8e195119d0a98004d392ecd2e88bce22a71528b057ea2fba1f4354c24ed662'\n"
                        "      FROZEN_PUBLIC_TOOL_BUNDLE_BYTES: '17983993'\n", 1)
    text = text.replace("          if ($env:FROZEN_PUBLIC_TOOL_RUN_ID -cnotmatch '^[1-9][0-9]+$' -or\n"
                        "              -not $env:FROZEN_PUBLIC_TOOL_ARTIFACT_NAME -or\n"
                        "              $env:FROZEN_PUBLIC_TOOL_BUNDLE_SHA256 -cnotmatch '^[0-9a-f]{64}$' -or\n",
                        "          if ($env:FROZEN_PUBLIC_TOOL_BUNDLE_SHA256 -cnotmatch '^[0-9a-f]{64}$' -or\n", 1)
    steps = yaml.safe_load(FRAGMENT.read_text())
    assert len(steps) == 6
    python_shell = '"${{ steps.python.outputs.python-path }}" -I -B {0}'
    for step in steps[:-1]:
        if step['shell'] == 'pwsh':
            assert step['run'].startswith(STAGING_PREFIX) and step['run'].endswith(STAGING_SUFFIX)
            code = step['run'][len(STAGING_PREFIX):-len(STAGING_SUFFIX)]
        else:
            assert step['shell'] in ('python', python_shell)
            code = step['run']
        assert code.endswith('\n') and "'@" not in code.splitlines()
        step['shell'] = 'pwsh'
        step['env'] = {'OWNER_VERIFIED_PYTHON': '${{ steps.python.outputs.python-path }}'}
        step['run'] = STAGING_PREFIX + code + STAGING_SUFFIX
    fetch = steps[-1]
    fetch['env']['OWNER_VERIFIED_PYTHON'] = '${{ steps.python.outputs.python-path }}'
    for name in ('FROZEN_PUBLIC_TOOL_BUNDLE_BYTES', 'FROZEN_PUBLIC_TOOL_BUNDLE_SHA256'):
        fetch['env'].pop(name, None)  # Original public consumers and Git fetch share job-level exact pins.
    FRAGMENT.write_text('# Closed replacement steps; not a standalone workflow.\n'
                        + yaml.dump(steps, Dumper=LiteralDumper, sort_keys=False, width=120))
    start = text.index('      - name: Frozen public compiler and extractor distributions\n')
    end = text.index('      - name: Public files at the shared fixed layout before input delivery\n', start)
    rendered = yaml.dump(steps, Dumper=LiteralDumper, sort_keys=False, width=120)
    text = text[:start] + ''.join(('      ' + line if line else '') + '\n' for line in rendered.splitlines()) + text[end:]
    CANDIDATE.write_bytes(text.encode('utf-8'))
    diff = ''.join(difflib.unified_diff(original.decode().splitlines(keepends=True), text.splitlines(keepends=True),
        fromfile='a/.github/workflows/cloud-derived-package-owner.disabled.yml',
        tofile='b/.github/workflows/cloud-derived-package-owner.disabled.yml'))
    (HERE / 'owner-public-git.closed.patch').write_text(diff)


if __name__ == '__main__':
    build()
