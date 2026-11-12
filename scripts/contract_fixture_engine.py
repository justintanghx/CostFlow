"""Fixed local Engine identity read, no Docker info/plugin enumeration.

HTTP parser retained verbatim from independently reviewed CI b38ac98258f9.
Only the official local npipe CLI, private no-auth/no-proxy config and fixed GET
are permitted. Raw Engine body is never written or returned.
"""
# ruff: noqa: E702
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import threading
import time
from pathlib import Path

DOCKER = r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
HOST = "npipe:////./pipe/dockerDesktopLinuxEngine"
ENGINE_ID = "1d143feb-27bd-418d-bbfc-88a9dea6e212"
ENGINE_WIRE_BYTES = 1024**2
ENGINE_HEADER_BYTES = 16384
ENGINE_REQUEST = (b"GET /v1.56/info HTTP/1.1\r\nHost: api.moby.localhost\r\n"
                  b"Connection: close\r\nAccept: application/json\r\n\r\n")


def require(value, code):
    if not value:
        raise RuntimeError(code)


def parse_engine_response(raw):
    """Accept one bounded HTTP response, retain only the exact Engine ID."""
    require(isinstance(raw, bytes) and len(raw) <= ENGINE_WIRE_BYTES, 'engine_wire_limit')
    end = raw.find(b'\r\n\r\n')
    require(0 < end < ENGINE_HEADER_BYTES and end + 4 <= ENGINE_HEADER_BYTES, 'engine_header_limit')
    lines = raw[:end].split(b'\r\n')
    require(1 <= len(lines) <= 65, 'engine_header_count')
    require(re.fullmatch(rb'HTTP/1\.[01] 200(?: [\x20-\x7e]*)?', lines[0]), 'engine_http_status')
    headers = {}
    for line in lines[1:]:
        require(0 < len(line) <= 8192 and b':' in line and not line.startswith((b' ', b'\t')), 'engine_header_syntax')
        name, value = line.split(b':', 1)
        require(re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name), 'engine_header_name')
        require(all(c == 9 or 32 <= c <= 126 for c in value), 'engine_header_value')
        name = name.lower()
        require(name not in headers, 'engine_duplicate_header')
        headers[name] = value.strip(b' \t')
    require(re.fullmatch(rb'application/json(?:;[ \t]*charset=utf-8)?', headers.get(b'content-type', b'').lower()), 'engine_content_type')
    require(b'content-encoding' not in headers, 'engine_encoded_body_rejected')
    require(b'trailer' not in headers, 'engine_trailers_rejected')
    framed = raw[end+4:]
    length, transfer = headers.get(b'content-length'), headers.get(b'transfer-encoding')
    require((length is None) != (transfer is None), 'engine_ambiguous_or_missing_frame')
    if length is not None:
        require(re.fullmatch(rb'0|[1-9][0-9]{0,7}', length), 'engine_length_syntax')
        require(int(length) == len(framed), 'engine_length_or_trailing_bytes')
        body = framed
    else:
        require(transfer.lower() == b'chunked', 'engine_transfer_encoding')
        body = bytearray()
        position, chunks = 0, 0
        while True:
            line_end = framed.find(b'\r\n', position, position+11)
            require(line_end >= position, 'engine_chunk_header')
            size_text = framed[position:line_end]
            require(re.fullmatch(rb'[0-9A-Fa-f]{1,8}', size_text), 'engine_chunk_size')
            size = int(size_text, 16)
            position = line_end + 2
            if size == 0:
                require(framed[position:] == b'\r\n', 'engine_chunk_trailer_or_extra_bytes')
                break
            chunks += 1
            require(chunks <= 4096 and size <= ENGINE_WIRE_BYTES-len(body), 'engine_chunk_limit')
            require(position + size + 2 <= len(framed) and framed[position+size:position+size+2] == b'\r\n', 'engine_chunk_truncated')
            body.extend(framed[position:position+size])
            position += size + 2
        body = bytes(body)
    require(0 < len(body) <= ENGINE_WIRE_BYTES, 'engine_body_limit')
    # Bound nesting and structural complexity before JSON allocation. JSON parser
    # still validates string escaping and syntax; no raw values appear in errors.
    depth, punctuation, in_string, escaped = 0, 0, False, False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                in_string = False
        elif byte == 34:
            in_string = True
        elif byte in (123, 91):
            depth += 1; punctuation += 1
            require(depth <= 64, 'engine_json_depth')
        elif byte in (125, 93):
            depth -= 1
            require(depth >= 0, 'engine_json_structure')
        elif byte in (44, 58):
            punctuation += 1
        require(punctuation <= 32768, 'engine_json_complexity')
    require(not in_string and depth == 0, 'engine_json_structure')
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'engine_json_duplicate_key')
            result[key] = value
        return result
    def nonfinite(_):
        raise RuntimeError('engine_json_nonfinite')
    def finite_float(text):
        number = float(text)
        require(math.isfinite(number), 'engine_json_nonfinite')
        return number
    try:
        value = json.loads(body.decode('utf-8'), object_pairs_hook=pairs, parse_constant=nonfinite, parse_float=finite_float)
    except (ValueError, UnicodeError, RecursionError):
        raise RuntimeError('engine_json_invalid') from None
    require(isinstance(value, dict), 'engine_json_object_required')
    identifier = value.get('ID')
    require(isinstance(identifier, str) and re.fullmatch(r'[A-Za-z0-9:_-]{1,128}', identifier), 'invalid_engine_id')
    return identifier


class LocalDocker:
    def __init__(self, directory):
        root = Path(directory).resolve()
        self.config = root / 'fixture-docker-config'
        self.disabled = root / 'fixture-disabled-bin'
        value = {'auths': {}, 'proxies': {}, 'credsStore': 'disabled-contract-fixture',
                 'cliPluginsExtraDirs': [str(self.disabled)]}
        if not self.config.exists():
            self.config.mkdir()
            self.disabled.mkdir()
            with (self.config / 'config.json').open('x', encoding='utf-8') as stream:
                json.dump(value, stream)
        require(self.disabled.is_dir() and not any(self.disabled.iterdir()), 'helper_directory_changed')
        require(json.loads((self.config / 'config.json').read_bytes()) == value, 'private_config_changed')
        self.env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR', 'SystemDrive', 'COMSPEC', 'TEMP', 'TMP')
                    if key in os.environ}
        self.env.update(PATH=str(self.disabled), PATHEXT='.EXE', NoDefaultCurrentDirectoryInExePath='1',
                        DOCKER_CLI_HINTS='false')
        self.prefix = [DOCKER, '--config', str(self.config), '--host', HOST]

    def args(self, *args):
        return [*self.prefix, *args]

    def engine(self, deadline):
        """One fixed readonly request, bounded stdout/stderr and joined threads."""
        remaining = min(15, deadline - time.monotonic())
        require(remaining > 0, 'engine_deadline')
        process = subprocess.Popen(self.args('system', 'dial-stdio'), env=self.env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        raw = bytearray()
        failures, eof = [], []
        stderr_bytes = [0]

        def read(stream, retain, limit):
            try:
                while True:
                    value = stream.read1(65536)
                    if not value:
                        break
                    if retain:
                        require(len(raw) + len(value) <= limit, 'engine_wire_limit')
                        raw.extend(value)
                    else:
                        stderr_bytes[0] += len(value)
                        require(stderr_bytes[0] <= limit, 'engine_stderr_limit')
                eof.append(retain)
            except BaseException as exc:
                failures.append(type(exc).__name__)

        def send():
            try:
                require(process.stdin.write(ENGINE_REQUEST) == len(ENGINE_REQUEST), 'engine_short_write')
                process.stdin.flush()  # Keep open until the server/stdout EOF.
            except BaseException as exc:
                failures.append(type(exc).__name__)

        threads = [threading.Thread(target=read, args=(process.stdout, True, ENGINE_WIRE_BYTES), daemon=True),
                   threading.Thread(target=read, args=(process.stderr, False, 32768), daemon=True),
                   threading.Thread(target=send, daemon=True)]
        try:
            for thread in threads:
                thread.start()
            try:
                code = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
                raise
            for thread in threads:
                thread.join(timeout=1)
            require(not any(t.is_alive() for t in threads) and not failures and len(eof) == 2 and code == 0,
                    'engine_transport_incomplete')
            identity = parse_engine_response(bytes(raw))
            require(identity == ENGINE_ID, 'engine_identity_changed')
            return {'id': identity, 'wire_sha256': hashlib.sha256(raw).hexdigest(),
                    'wire_bytes': len(raw), 'stderr_bytes': stderr_bytes[0]}
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            for thread in threads:
                thread.join(timeout=1)
            if not any(t.is_alive() for t in threads):
                process.stdin.close()
                process.stdout.close()
                process.stderr.close()
