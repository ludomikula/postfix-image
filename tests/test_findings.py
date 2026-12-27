"""Unit tests of findings.py and of the list itself. No network and no Docker."""

import datetime
import json
import unittest
from pathlib import Path

from findings import MAX_DAYS, FindingsError, accepted_findings, blocking_findings

TODAY = datetime.date(2026, 12, 27)
ENTRY = {"id": "CVE-2026-1", "package": "libcrypto3", "reason": "not used here",
         "accepted": "2026-12-27", "expires": "2027-01-25"}  # 30 dates, both ends included
KEY = ("CVE-2026-1", "libcrypto3")
FINDINGS = [
    {"VulnerabilityID": "CVE-2026-1", "PkgName": "libcrypto3", "Severity": "HIGH"},
    {"VulnerabilityID": "CVE-2026-1", "PkgName": "libssl3", "Severity": "HIGH"},
    {"VulnerabilityID": "CVE-2026-2", "PkgName": "libcrypto3", "Severity": "CRITICAL"},
    {"VulnerabilityID": "CVE-2026-3", "PkgName": "libcrypto3", "Severity": "MEDIUM"},
    {"RuleID": "key", "Severity": "HIGH"},
]
ALL = ["CVE-2026-1", "CVE-2026-1", "CVE-2026-2", "key"]


def days(count):
    return TODAY + datetime.timedelta(days=count)


class Findings(unittest.TestCase):
    def check(self, entries, today, blocks, expired=0):
        valid, old = accepted_findings(json.dumps(entries), today)
        found = blocking_findings(FINDINGS, valid)
        print(f"  {today} {entries} blocks {found} expired {len(old)}")
        self.assertEqual((found, len(old)), (blocks, expired))

    def test_empty_list_blocks_everything(self):
        self.check([], TODAY, ALL)

    def test_only_that_finding_in_that_package(self):
        self.check([ENTRY], TODAY, ALL[1:])
        valid = accepted_findings(json.dumps([ENTRY]), TODAY)[0]
        listed, other = FINDINGS[:2]  # the same id in two packages
        self.assertEqual(blocking_findings([listed], valid), [])
        self.assertEqual(blocking_findings([other], valid), ["CVE-2026-1"])
        self.assertEqual(accepted_findings(json.dumps([ENTRY]), TODAY)[0], {KEY: ENTRY})

    def test_ends_after_its_last_day(self):
        self.assertEqual(MAX_DAYS, 30)
        self.check([ENTRY], days(29), ALL[1:])
        self.check([ENTRY], days(30), ALL, expired=1)
        self.check([{**ENTRY, "expires": ENTRY["accepted"]}], TODAY, ALL[1:])

    def test_a_long_period_does_not_become_valid_by_waiting(self):
        for expires in (days(30), days(90)):
            for today in (TODAY, days(29), days(89), days(91)):
                with self.assertRaises(FindingsError):
                    accepted_findings(json.dumps([{**ENTRY, "expires": expires.isoformat()}]), today)

    def test_refused(self):
        later = {**ENTRY, "accepted": days(1).isoformat()}
        for text in (later, {**ENTRY, "expires": days(-1).isoformat()}, {**ENTRY, "expires": "soon"}, {**ENTRY, "accepted": "soon"}, {**ENTRY, "reason": " "}, {**ENTRY, "reason": None}, {**ENTRY, "id": "key"},
                     {**ENTRY, "id": "*"}, {**ENTRY, "id": "CVE-*"}, {**ENTRY, "version": "1"}, "CVE-2026-1",
                     *({k: v for k, v in ENTRY.items() if k != missing} for missing in ENTRY)):
            with self.assertRaises(FindingsError) as refusal:
                accepted_findings(json.dumps([text]), TODAY)
            print(f"  refused: {str(refusal.exception)[:110]}")
        twice = json.dumps([ENTRY]).replace('"expires"', '"expires": "2027-03-01", "expires"')
        for text in ("", "no json", "{}", twice, json.dumps([ENTRY, ENTRY])):
            with self.assertRaises(FindingsError):
                accepted_findings(text, TODAY)

    def test_the_list_itself(self):
        text = (Path(__file__).resolve().parent / "accepted-findings.json").read_text()
        valid, expired = accepted_findings(text, datetime.datetime.now(datetime.timezone.utc).date())
        print(f"  accepted {sorted(valid)} expired {len(expired)}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
