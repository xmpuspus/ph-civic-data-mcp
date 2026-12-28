"""Bounded issue text for the weekly job. Never publish raw pytest output."""

from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

_UNAVAILABLE = "upstream unavailable"
_FORBIDDEN = "upstream unavailable (HTTP 403)"
_TIMEOUT = "upstream unavailable (ConnectTimeout)"


def failure_hint(result: object) -> str:
    """Only annotate the failed response check, never subsequent value assertions."""
    if not isinstance(result, dict) or result.get("data_status") != "unavailable":
        return "unexpected response"
    for note in result.get("caveats") or []:
        if not isinstance(note, str):
            continue
        if note.startswith("IBTrACS ERDDAP endpoint unavailable (ConnectTimeout:"):
            return _TIMEOUT
        if note.startswith(
            (
                "Cloudflare blocked this request (status 403,",
                "COMELEC results archive returned status 403:",
                "COMELEC results archive unavailable (RuntimeError: COMELEC results archive returned status 403:",
            )
        ):
            return _FORBIDDEN
    return _UNAVAILABLE


def summarize(path: Path) -> str:
    try:
        root = ET.parse(path)
    except (OSError, ET.ParseError):
        return ""
    counts = Counter()
    for case in root.iter("testcase"):
        failure = case.find("failure")
        module = case.get("classname")
        source = "Other"
        if module == "tests.test_v080_comelec_live":
            source = "COMELEC"
        elif module == "tests.test_v080_gazette_live":
            source = "Official Gazette"
        elif (
            module == "tests.test_v020_sources"
            and case.get("name") == "test_ibtracs_historical_typhoons"
        ):
            source = "NOAA IBTrACS"

        if case.find("error") is not None:
            counts[source, "test error"] += 1
        if failure is not None:
            message = failure.get("message", "").partition("\n")[0]
            hint = message.removeprefix("AssertionError: ")
            if source != "Other" and hint in (_UNAVAILABLE, _FORBIDDEN, _TIMEOUT):
                reason = hint
            elif message.startswith(("assert ", "AssertionError", "unexpected response")):
                reason = "assertion failed"
            else:
                reason = "unclassified failure"
            counts[source, reason] += 1
    return "; ".join(f"{src}: {reason} ×{n}" for (src, reason), n in sorted(counts.items()))


if __name__ == "__main__":
    import sys

    print("summary=" + summarize(Path(sys.argv[1])))
