"""Synthetic pytest JUnit reports only. No provider requests."""

from tests.live_report import failure_hint, summarize


def test_mixed_report(tmp_path):
    path = tmp_path / "report.xml"
    path.write_text("""<testsuites><testsuite>
    <testcase classname="tests.test_v020_sources" name="test_ibtracs_historical_typhoons">
      <failure message="AssertionError: upstream unavailable (ConnectTimeout)&#10;assert False"/>
    </testcase>
    <testcase classname="tests.test_v080_comelec_live">
      <failure message="AssertionError: upstream unavailable (HTTP 403)"/>
    </testcase>
    <testcase classname="tests.test_v080_gazette_live">
      <failure message="AssertionError: upstream unavailable (HTTP 403)&#10;@private"/>
    </testcase>
    <testcase classname="tests.test_v080_gazette_live">
      <failure message="AssertionError: upstream unavailable (HTTP 403)"/>
    </testcase>
    <testcase classname="tests.test_v080_comelec_live">
      <failure message="assert 403 == 20">ConnectTimeout</failure>
    </testcase>
    <testcase classname="tests.test_v020_sources" name="other"><error/></testcase>
    <testcase classname="@private"><failure message="ValueError: 403"/></testcase>
    <testcase><skipped/></testcase><testcase/>
    </testsuite></testsuites>""")
    assert summarize(path) == (
        "COMELEC: assertion failed ×1; COMELEC: upstream unavailable (HTTP 403) ×1; "
        "NOAA IBTrACS: upstream unavailable (ConnectTimeout) ×1; "
        "Official Gazette: upstream unavailable (HTTP 403) ×2; "
        "Other: test error ×1; Other: unclassified failure ×1"
    )


def test_no_diagnosis_without_evidence(tmp_path):
    path = tmp_path / "report.xml"
    assert summarize(path) == ""
    path.write_text("<truncated")
    assert summarize(path) == ""
    path.write_text("<testsuite><testcase/><testcase><skipped/></testcase></testsuite>")
    assert summarize(path) == ""


def test_hint_requires_unavailable_status_and_specific_diagnostic():
    for note, expected in [
        ("IBTrACS ERDDAP endpoint unavailable (ConnectTimeout: slow).", " (ConnectTimeout)"),
        ("Cloudflare blocked this request (status 403, content-type 'text/html').", " (HTTP 403)"),
        ("COMELEC results archive returned status 403: denied", " (HTTP 403)"),
        ("unexpected count 403", ""),
    ]:
        result = {"data_status": "unavailable", "caveats": [note]}
        assert failure_hint(result) == "upstream unavailable" + expected
        result["data_status"] = "indeterminate"
        assert failure_hint(result) == "unexpected response"
