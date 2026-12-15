"""Extract a reconciled site schedule from a multi-project approval's own files."""
from __future__ import annotations

import asyncio
import hashlib
import io
import re
import zipfile
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal

from .native_attachments import approval_files, signed_approval_file

LIMIT = 64 * 1024 * 1024


def _number(value):
    text = str(value).strip().replace("$", "").replace(",", "")
    return Decimal(text) if re.fullmatch(r"\d{1,9}(?:\.\d{1,18})?", text) else None


def _members(archive):
    members = archive.infolist()
    if len(members) > 512 or sum(f.file_size for f in members) > 80 * 1024 * 1024:
        raise ValueError("approval_table_too_large")
    return members


def _tables(payload):
    from openpyxl import load_workbook

    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        for entry in _members(archive):
            if entry.filename.endswith((".xml", ".rels")):
                text = archive.read(entry).lower()
                if b"<!doctype" in text or b"<!entity" in text:
                    raise ValueError("approval_table_invalid")
    book = load_workbook(io.BytesIO(payload), read_only=True, data_only=True, keep_links=False)
    try:
        if len(book.worksheets) > 20:
            raise ValueError("approval_table_too_large")
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            if (sheet.max_row or 0) > 3000 or (sheet.max_column or 0) > 80:
                raise ValueError("approval_table_too_large")
            yield list(sheet.iter_rows(values_only=True, max_row=sheet.max_row or 3000,
                                       max_col=sheet.max_column or 80))
    finally:
        book.close()


def _statement_lines(rows):
    """Accept an unlabelled invoice register only with independent line and footer checks."""
    rows = [r for r in rows if any(v not in (None, "") for v in r)]
    if len(rows) < 4:
        return []
    footer = rows[-1]
    totals = [i for i, v in enumerate(footer) if re.fullmatch(r"(?:grand )?total:?", str(v).strip(), re.I)]
    if len(totals) != 1 or totals[0] < 2:
        return []
    site = totals[0]
    amounts = [i for i in range(site + 1, len(footer)) if _number(footer[i])]
    if len(amounts) != 1:
        return []
    price = amounts[0]
    records, invoices = [], set()
    for row in rows[:-1]:
        if not records and not _number(row[site - 2]) and sum(v not in ("", None) for v in row) == 1:
            continue
        reference = str(row[site - 1]).strip()
        label = " ".join(str(row[site] or "").split())
        amount = _number(row[price])
        if (_number(row[site - 2]) != len(records) + 1 or reference in invoices
                or not re.fullmatch(r"\d{3,}(?:-\d+)+", reference)
                or not re.match(r"^\d{1,6}\s+(?=.*[a-z])", label, re.I) or len(label) > 180
                or not amount or amount.as_tuple().exponent < -2
                or not any(_number(v) == amount for v in row[site + 1:price])):
            return []
        invoices.add(reference)
        records.append((label, int(amount * 100)))
    declared = (_number(footer[price]) * 100).to_integral_value(rounding=ROUND_HALF_UP)
    return records if len(records) >= 3 and sum(n for _, n in records) == declared else []


def _crew_payroll(tables, total, work):
    """Tie the payroll amount of each worker to their shifts in the same workbook."""
    daily, pay, hours_per_day = [], [], set()
    for sheet in tables:
        for line in sheet[:20]:
            for value in line:
                note = re.search(r"\b1 day is equivalent to (\d{1,2}) hours\b", str(value), re.I)
                if note:
                    hours_per_day.add(int(note[1]))
        for pos, row in enumerate(sheet[:16]):
            titles = [" ".join(str(v or "").lower().split()) for v in row]
            if {"workers", "working days", "overtime", "rate per day", "total amount"} <= set(titles):
                pay.append((titles, sheet[pos + 1:]))
                break
            if {"date", "worker", "project", "hours"} <= set(titles):
                daily.append((titles, sheet[pos + 1:]))
                break
    if not pay or not daily:
        return None
    if len(pay) != 1 or len(daily) != 1 or len(hours_per_day) != 1 or 0 in hours_per_day:
        return []
    hours = hours_per_day.pop()
    shifts = defaultdict(list)
    titles, rows = daily[0]
    for row in rows:
        person, raw, amount = (row[titles.index(h)] for h in ("worker", "project", "hours"))
        if not any((person, raw, amount)):
            continue
        if not amount and re.fullmatch(r"sick leave|unpaid leave|holiday", str(raw).strip(), re.I):
            continue
        label = " ".join(str(raw or "").split())
        if not person or not label or len(label) > 180 or not _number(amount):
            return []
        shifts[tuple(sorted(str(person).casefold().split()))].append((label, _number(amount)))
    if any(int(n) != len(shifts) for n in re.findall(r"\b(\d+)\s+workers?\b", work, re.I)):
        return []
    titles, rows = pay[0]
    billed = []
    for row in rows:
        name, days, extra, rate, gross = (row[titles.index(h)] for h in
                                          ("workers", "working days", "overtime", "rate per day", "total amount"))
        if not days and not gross:
            continue
        if not name and not gross and re.match(r"^(?:note:\s*)?1 day is equivalent to ", str(days), re.I):
            continue
        if not name and not days and _number(gross) == Decimal(total) / 100:
            continue
        days, extra, rate, gross = _number(days), _number(extra or 0), _number(rate), _number(gross)
        if not name or not days or extra is None or not rate or not gross or gross * 100 != int(gross * 100):
            return []
        # No implied overtime rate. Use only the printed amount and duration.
        if (not extra and gross != days * rate) or gross < days * rate:
            return []
        parts = tuple(sorted(str(name).casefold().split()))
        matching = [n for n in shifts if _same_worker(n, parts)]
        if len(matching) != 1:
            return []
        work = shifts.pop(matching[0])
        # Excel stores thirds of a shift as floating point hours.
        duration = sum(v for _, v in work)
        if abs(duration - (days + extra) * hours) > Decimal("0.00000001"):
            return []
        exact = [gross * 100 * v / duration for _, v in work]
        amounts = [int(v) for v in exact]
        for i in sorted(range(len(work)), key=lambda i: amounts[i] - exact[i])[:int(gross * 100) - sum(amounts)]:
            amounts[i] += 1
        billed.extend((label, value) for (label, _), value in zip(work, amounts, strict=True))
    return billed if not shifts and sum(v for _, v in billed) == total else []


def _same_worker(a, b):
    if a == b:
        return True
    # A clipped name token is admissible only alongside two exact name tokens.
    common = Counter(a) & Counter(b)
    left = list((Counter(a) - common).elements())
    right = list((Counter(b) - common).elements())
    return (sum(common.values()) >= 2 and len(left) == len(right) == 1
            and min(len(left[0]), len(right[0])) >= 3 and abs(len(left[0]) - len(right[0])) == 1
            and (left[0].startswith(right[0]) or right[0].startswith(left[0])))


def _read_schedule(payload, total, work=""):
    priced, time, workers, units = [], Counter(), set(), set()
    by_worker, subtotals = defaultdict(Counter), defaultdict(list)
    omitted = set()
    tables = list(_tables(payload))
    payroll = _crew_payroll(tables, total, work)
    if payroll is not None:
        if len(payroll) < 2 or len(payroll) > 500:
            return None
        return {"basis": "attachment_prices", "rows": payroll}
    for rows in tables:
        for pos, row in enumerate(rows[:16]):
            headers = [" ".join(str(v or "").lower().split()) for v in row]
            sites = [i for i, h in enumerate(headers) if h in {"project", "project name", "job address", "job site"}]
            if not sites:
                continue
            money = [i for i, h in enumerate(headers) if h in {"amount", "invoice amount", "total amount"}]
            if not money and "total" in headers and "rate/hour" in headers:
                money = [headers.index("total")]
            # Time sheets often print the same shifts sorted by worker and
            # by site side by side. Read one complete column set only.
            site = sites[0]
            measures = [i for i, h in enumerate(headers[:sites[1] if len(sites) > 1 else len(headers)])
                        if h in {"days", "hours", "hrs", "days worked", "hours worked"}]
            billed = len(money) == 1 and len(sites) == 1
            if not billed and (money or len(measures) != 1 or "worker" not in headers):
                continue
            amount = money[0] if billed else measures[0]
            if not billed:
                unit = "days" if "day" in headers[amount] else "hours"
                units.add(unit)
                subtotal = next((i for i, h in enumerate(headers) if h == f"total {unit} per worker"), None)
            for line in rows[pos + 1:]:
                raw = " ".join(str(line[site] or "").split())
                if billed and line[amount] in (None, 0, ""):
                    continue
                if not raw or re.fullmatch(r"(?:grand |sub ?)?total[: ]*|project", raw, re.I):
                    continue
                if billed and str(line[amount]).strip().lower() in {"total", "amount", "invoice amount"}:
                    continue
                weight = _number(line[amount])
                if not billed:
                    worker = " ".join(str(line[headers.index("worker")] or "").casefold().split())
                    if subtotal is not None and line[subtotal] not in (None, ""):
                        subtotals[worker].append(_number(line[subtotal]))
                    if line[amount] in (None, "") and re.fullmatch(r"holiday(?: pay)?", raw, re.I):
                        omitted.add(worker)
                        continue
                if not weight or len(raw) > 180 or raw.startswith(("#", "=")):
                    return None
                if billed:
                    priced.append((raw, int((weight * 100).to_integral_value(rounding=ROUND_HALF_UP))))
                else:
                    workers.add(worker)
                    by_worker[worker][raw] += weight
                    time[raw] += weight
            break
        else:
            priced.extend(_statement_lines(rows))
    if priced:
        if not time and len(priced) >= 2 and sum(v for _, v in priced) == total:
            return {"basis": "attachment_prices", "rows": priced}
        return None
    if any(not w or w not in workers or subtotals[w] != [sum(by_worker[w].values())] for w in omitted):
        return None
    if len(workers) > 1 and re.findall(r"\b(\d+)\s+workers?\b", work, re.I) == ["1"]:
        # A single named worker can have a line in a whole crew's attachment.
        parts = {" ".join(v.casefold().split()) for v in re.split(r"\n|\s+-\s+", work)}
        names = [w for w in workers & parts if len(w.split()) >= 2]
        if len(names) != 1 or subtotals[names[0]] != [sum(by_worker[names[0]].values())]:
            return None
        workers, time = set(names), by_worker[names[0]]
    if 2 <= len(time) <= 200 and len(units) == 1 and workers and "" not in workers:
        # No prices per site. Retain the independently reported work units.
        return {"basis": "attachment_time", "workers": len(workers), "unit": units.pop(),
                "rows": [(k, str(v)) for k, v in sorted(time.items())]}
    return None


def _pdf_lines(page):
    words = sorted(page.get_text("words"), key=lambda w: w[1])
    if len(words) > 15000:
        raise ValueError("approval_table_too_large")
    line = []
    for word in words:
        if line and word[1] - line[0][1] > 1.5:
            yield sorted(line, key=lambda w: w[0])
            line = []
        line.append(word)
    if line:
        yield sorted(line, key=lambda w: w[0])


def _pdf_schedule(payload, total):
    """Read only labeled columns. Reconcile hourly shifts to each worker's printed subtotal."""
    import pymupdf

    with pymupdf.open(stream=payload, filetype="pdf") as doc:
        if doc.needs_pass or len(doc) > 16:
            return None
        lines = (line for page in doc for line in _pdf_lines(page))
        return _payroll_or_receipts(lines, total)


def _payroll_or_receipts(lines, total):
    billed, scopes, shifts = [], [], []
    mode, hours_total = "", None
    for line in lines:
        words = [w[4] for w in line]
        text = " ".join(words)
        if text.startswith("Date Employee Name: Schedule Project Address: Project Name:") and "Total Hour" in text:
            mode, site, scope = "hours", line[4][0], line[6][0]
            trade_end = line[8][0]
            if words[8] == "Lead:":
                # In these exports the column headings are centered but
                # the body text is left aligned. Lead is a person, not a trade.
                centers = [(line[i][0] + line[j][2]) / 2 for i, j in ((3, 3), (4, 5), (6, 7), (8, 8))]
                site, scope, trade_end = [(a + b) / 2 for a, b in zip(centers[:-1], centers[1:], strict=True)]
            continue
        if text.startswith("Employee Name: Schedule: Total Hour(s): Date: PayRate Total $$ Projects Name: Projects Description:"):
            mode, site, scope = "daily", line[9][0], line[11][0]
            continue
        if text.endswith("Project and Date Sum of Total Amount"):
            mode, site = "receipts", line[-7][0]
            continue
        if mode == "receipts":
            # A pivot table next to the receipts is the same money, grouped.
            row = " ".join(w[4] for w in line if w[0] < site - 1)
            receipt = re.fullmatch(r"\d+-[a-zA-Z]{3}-\d{2,4} \$\s*([\d,.]+) (.+)", row)
            if receipt and (price := _number(receipt[1])):
                billed.append((receipt[2], int(price * 100)))
            continue
        if not mode:
            continue
        # Adjacent cells can be emitted as a single word. A word crossing
        # into the next column must not turn the work type into a street.
        label = " ".join(w[4] for w in line if site - 1.5 <= w[0] < scope - 1.5 and w[2] <= scope + 1)
        if mode == "daily":
            match = re.search(r"\bWork\s+([\d.]+)\s+\d+/\d+/\d{4}\s+\$([\d,.]+)\s+\$([\d,.]+)\b", text)
            if match:
                hours, rate, price = map(_number, match.groups())
                if not label or not hours or not rate or price != rate * hours:
                    return None
                billed.append((label, int(price * 100)))
            continue
        if re.match(r"^\d{4}/\d{1,2}/\d{1,2} ", text):
            hours = _number(words[-1])
            # Text in the preceding work column can run up against the hours.
            # Only accept the suffix when both printed subtotals also reconcile.
            if not hours and (tail := re.fullmatch(r"[A-Za-z]+(\d{1,2})", words[-1])):
                hours = _number(tail[1])
            if hours and label:
                trade = " ".join(w[4] for w in line[:-1]
                                 if scope - 1.5 <= w[0] < trade_end - 1.5 and w[2] <= trade_end + 1)
                shifts.append((label, hours, trade if "Work" in words else ""))
        elif re.match(r"^Total (?:Hours|Hrs) ", text):
            hours_total = _number(words[-1])
        elif shifts and re.match(r"^Pay\s*Rate\b", text, re.I):
            amounts = re.findall(r"\$\s*([\d,.]+)", text)
            if len(amounts) != 2 or hours_total != sum(h for _, h, _ in shifts):
                return None
            rate, subtotal = map(_number, amounts)
            if not rate or hours_total * rate != subtotal:
                return None
            for label, hours, trade in shifts:
                billed.append((label, int(hours * rate * 100)))
                scopes.append(trade)
            shifts, hours_total = [], None
    if shifts or len(billed) < 2 or len(billed) > 500 or sum(price for _, price in billed) != total:
        return None
    return {"basis": "attachment_prices", "rows": billed,
            **({"hourly_trades": scopes} if len(scopes) == len(billed) else {})}


def schedule_files(form):
    return [(meta, url) for meta, url in approval_files(form)
            if meta["type"] == "attachmentV2" and (
                meta["name"].lower().endswith((".xlsx", ".pdf")) or
                re.search(r"(?:time[ _-]?sheet|crew[ _-]?calendar).*\.(?:jpe?g|png)$", meta["name"], re.I))]


async def _fetch(client, url, *, span=None, version=None):
    if not signed_approval_file(url):
        raise ValueError("invalid_file_link")
    data = bytearray()
    headers = {"Accept-Encoding": "identity"}
    if span:
        headers["Range"] = f"bytes={span[0]}-{span[1]-1}"
    async with client.stream("GET", url, follow_redirects=False, headers=headers) as res:
        tag = res.headers.get("etag", "")
        if res.status_code == 206 and span:
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", res.headers.get("content-range", ""))
            if not match:
                raise ValueError("approval_table_range_invalid")
            start, last, size = map(int, match.groups())
            if (size > LIMIT or start != span[0] or last != min(span[1], size)-1 or last < start
                    or version and version != (tag, size)):
                raise ValueError("approval_table_range_changed")
            limit = last - start + 1
        elif res.status_code == 200 and not version:
            limit = LIMIT
        else:
            raise ValueError("approval_table_unavailable")
        async for block in res.aiter_bytes(65536):
            data.extend(block)
            if len(data) > limit:
                raise ValueError("approval_table_too_large")
        if res.status_code == 206:
            if len(data) != limit:
                raise ValueError("approval_table_incomplete")
            return bytes(data), (tag, size)
    return bytes(data), (tag, len(data))


async def _workbook(client, url):
    """Read every workbook part except embedded pictures on large, versioned XLSX files."""
    first, version = await _fetch(client, url, span=(0, 32768))
    tag, size = version
    if len(first) == size:
        return first, "sha256"
    if size < 1024 * 1024 or not tag or tag.startswith("W/"):
        return (await _fetch(client, url))[0], "sha256"
    # Keep original offsets for the ZIP directory. A skipped picture never
    # supplies a cell, a sheet relationship or a formula result.
    buf = io.BytesIO(first)

    async def fill(start, end):
        part, _ = await _fetch(client, url, span=(start, end), version=version)
        buf.seek(start)
        buf.write(part)

    tail = size - 65558
    await fill(tail, size)
    with zipfile.ZipFile(buf) as archive:
        members = sorted(_members(archive), key=lambda entry: entry.header_offset)
        pictures = {f.filename for f in members if re.fullmatch(
            r"xl/media/[^/]+\.(?:png|jpe?g|gif|bmp|tiff?|emf|wmf|webp)", f.filename, re.I)}
        if not pictures:
            await fill(len(first), tail)
            return buf.getvalue(), "sha256"
        pos = len(first)
        runs = []
        for entry, following in zip(members, members[1:] + [None], strict=True):
            if entry.filename not in pictures:
                continue
            if pos < min(tail, entry.header_offset):
                runs.append((pos, min(tail, entry.header_offset)))
            pos = max(pos, following.header_offset if following else archive.start_dir)
        if pos < tail:
            runs.append((pos, tail))
        if len(runs) > 8:
            await fill(len(first), tail)
            return buf.getvalue(), "sha256"
        for start, end in runs:
            await fill(start, end)
        # Verify each retained member's CRC. The digest describes only this
        # table archive, never the bytes of the original attachment.
        tables = io.BytesIO()
        with zipfile.ZipFile(tables, "w") as target:
            for entry in members:
                if entry.filename not in pictures:
                    target.writestr(zipfile.ZipInfo(entry.filename), archive.read(entry))
        return tables.getvalue(), "table_archive_sha256"


async def read_site_schedule(client, form, total, work=""):
    files = schedule_files(form)
    if not files or total <= 0:
        return None
    schedules = []
    sheets = [(m, u) for m, u in files if m["name"].lower().endswith(".xlsx")]
    documents = [pair for pair in files if pair[0]["name"].lower().endswith(".pdf")]
    candidates = sheets or documents or files
    if len(candidates) > 6:
        return None
    for meta, url in candidates:
        try:
            is_workbook = meta["name"].lower().endswith(".xlsx")
            if is_workbook:
                payload, hash_field = await asyncio.wait_for(_workbook(client, url), 180)
                evidence = await asyncio.to_thread(_read_schedule, payload, total, work)
            else:
                payload, _ = await asyncio.wait_for(_fetch(client, url), 40)
                hash_field = "sha256"
                if documents:
                    evidence = await asyncio.to_thread(_pdf_schedule, payload, total)
                elif len(candidates) == 1:
                    from .approval_calendar import calendar_image

                    evidence = await asyncio.to_thread(calendar_image, payload)
                else:
                    return None
        except Exception:
            # Never expose a signed URL or turn an incomplete download into
            # an allocation. The verified form remains independently usable.
            return None
        if evidence:
            schedules.append({**evidence, hash_field: hashlib.sha256(payload).hexdigest()})
    priced = [s for s in schedules if s["basis"] == "attachment_prices"]
    candidates = priced or schedules
    if candidates and all(c == candidates[0] for c in candidates):
        return candidates[0]
    return None


async def instance_site_schedule(instance, tenant_key, *, previous=None):
    """Look up only sheets belonging to a single unallocated native item."""
    import httpx

    from costflow.services.source_flow_details import is_multiple_project_label

    from .native_approval_source import native_source_values

    try:
        form = instance["form"]
        if not schedule_files(form):
            return None
        packet = native_source_values(instance, tenant_key)["raw_json"]["_original_form"]
        items = packet["native_details"]
        if len(items) != 1 or not is_multiple_project_label(items[0].get("project")):
            return None
        if previous and (stored := await previous()):
            # The adapter checks the item, totals and stable file identities.
            # Rotating download signatures alone do not require a second parse.
            old = {"raw_json": {"_original_form": stored}}
            verified = native_source_values(instance, tenant_key, old)["raw_json"]["_original_form"]
            if (stored.get("approval_code") == packet["approval_code"]
                    and stored.get("request_no") == packet["request_no"]
                    and (schedule := verified["native_details"][0].get("site_schedule"))):
                return schedule
        async with httpx.AsyncClient(timeout=12) as client:
            return await read_site_schedule(client, form, packet["total_minor"], str(items[0].get("work_description") or ""))
    except (ValueError, TypeError, KeyError):
        return None
