"""Which findings of the vulnerability scan block a release, and which were reviewed. Standard library only."""

import datetime
import json
import re

BLOCKING_SEVERITIES = ("CRITICAL", "HIGH")
FIELDS = {"id", "package", "reason", "accepted", "expires"}
MAX_DAYS = 30  # the calendar dates an acceptance may count for, the first and the last included
VULNERABILITY = re.compile(r"(CVE|GHSA|ALPINE|GO)-[A-Za-z0-9-]+")


class FindingsError(Exception):
    """The list of accepted findings is not usable. Nothing in it counts then."""


def once(pairs):
    """The fields of a JSON object. json keeps the last of a repeated one, which could hide an earlier end date."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise FindingsError(f"a field is written twice: {[name for name, _ in pairs]}")
    return fields


def accepted_findings(text, today):
    """The acceptances in force today, as {(id, package): entry}, and the expired entries."""
    try:
        entries = json.loads(text, object_pairs_hook=once)
    except ValueError as error:
        raise FindingsError(f"not JSON: {error}") from error
    if not isinstance(entries, list):
        raise FindingsError("not a list")
    valid, expired, seen = {}, [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != FIELDS or not all(isinstance(v, str) and v.strip() for v in entry.values()):
            raise FindingsError(f"an entry needs exactly {sorted(FIELDS)}, none empty: {entry}")
        if not VULNERABILITY.fullmatch(entry["id"]):
            raise FindingsError(f"not a vulnerability id: {entry['id']}")
        try:
            begins, expires = (datetime.date.fromisoformat(entry[field]) for field in ("accepted", "expires"))
        except ValueError as error:
            raise FindingsError(f"{entry['id']}: {error}") from error
        key = entry["id"], entry["package"]
        if key in seen:
            raise FindingsError(f"listed twice: {key}")
        seen.add(key)
        if begins > today:
            raise FindingsError(f"{entry['id']}: accepted on {begins}, which is still to come")
        # Counted from the recorded date and not from today: a date too far away must not become valid by waiting.
        if not begins <= expires < begins + datetime.timedelta(days=MAX_DAYS):
            raise FindingsError(f"{entry['id']}: {begins} to {expires} is not a period of 1 to {MAX_DAYS} days")
        if expires < today:
            expired.append(entry)
        else:
            valid[key] = entry
    return valid, expired


def blocking_findings(findings, valid):
    """Ids of the critical and high findings nobody accepted. A secret has no VulnerabilityID and cannot be accepted."""
    return [f.get("VulnerabilityID") or f["RuleID"] for f in findings if f["Severity"] in BLOCKING_SEVERITIES
            and not (f.get("VulnerabilityID") and (f["VulnerabilityID"], f.get("PkgName")) in valid)]
