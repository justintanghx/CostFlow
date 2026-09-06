"""Reject oversized bodies while streaming, before JSON parsing or retention."""

from costflow.services.financial_ledger_limits import LEDGER_REQUEST_PATHS, MAX_LEDGER_REQUEST_BYTES


def request_body_limit(method, path, default):
    return MAX_LEDGER_REQUEST_BYTES if method == "POST" and path in LEDGER_REQUEST_PATHS else default


async def bounded_request_body(request, limit):
    declared = request.headers.get("content-length", "")
    if limit and declared.isdecimal():
        try:
            if int(declared) > limit:
                return None
        except ValueError:
            return None
    retained = bytearray()
    async for part in request.stream():
        if limit and len(retained) + len(part) > limit:
            return None
        retained.extend(part)
    body = bytes(retained)
    # Match Request.body()'s cache contract: BaseHTTPMiddleware forwards this
    # cache. Replacing Request with another receive callable would instead pass
    # an empty body after consuming the original request's stream.
    request._body = body
    return body
