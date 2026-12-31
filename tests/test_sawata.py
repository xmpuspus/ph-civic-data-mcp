"""Qualified historical names in the packaged 2026-Q3 PSGC."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from ph_civic_data_mcp.sources import psgc

_MUNICIPALITY = "Municipality of San Isidro, Davao del Norte"
_BARANGAY = "Barangay Sawata, San Isidro, Davao del Norte"


class TestSawata(IsolatedAsyncioTestCase):
    async def test_qualified_renames(self):
        for former, current, name, code, parent in [
            (_MUNICIPALITY, "Municipality of Sawata", "Sawata", "1102324000", "1102300000"),
            (_BARANGAY, "Barangay Poblacion, Sawata", "Poblacion", "1102324013", "1102324000"),
        ]:
            with self.subTest(query=former):
                today = await psgc.resolve_ph_location(f"{current}, Davao del Norte")
                result = await psgc.resolve_ph_location(former)
                self.assertTrue(result["matched"])
                self.assertEqual(result["psgc_10digit_code"], code)
                self.assertEqual(result["parent_psgc_10digit_code"], parent)
                self.assertEqual(result["name"], name)
                self.assertEqual(result["psgc_edition"], "2026-Q3")
                self.assertIn("RA 11814", result["caveats"][0])
                for key in ("psgc_code", "psgc_10digit_code", "level", "source_url"):
                    self.assertEqual(result[key], today[key])

    async def test_typed_variants(self):
        for query, code in [
            ("San Isidro Municipality, Davao del Norte", "1102324000"),
            ("  MUNICIPALITY   of San Isidro , Davao DEL Norte ", "1102324000"),
            ("Brgy. Sawata, Municipality of San Isidro, Davao del Norte", "1102324013"),
            ("brgy  SAWATA , San Isidro Municipality, Province of Davao del Norte", "1102324013"),
        ]:
            with self.subTest(query=query):
                result = await psgc.resolve_ph_location(query)
                self.assertTrue(result["matched"])
                self.assertEqual(result["psgc_10digit_code"], code)

    async def test_current_precedence_and_ambiguity(self):
        current = await psgc.resolve_ph_location("Sawata")
        self.assertEqual(current["psgc_10digit_code"], "1102324000")
        other = await psgc.resolve_ph_location("Municipality of San Isidro, Davao Oriental")
        self.assertEqual(other["psgc_10digit_code"], "1102510000")
        for query in ("San Isidro", "San Isidro, Davao del Norte", "San Isidro, Davao Oriental"):
            result = await psgc.resolve_ph_location(query)
            self.assertFalse(result["matched"])
            self.assertTrue(result["ambiguous"])

    async def test_no_partial_or_cross_level_joins(self):
        for query in (
            "Barangay Sawata, San Isidro",
            "Barangay Sawata, Sawata, Davao del Norte",
            "Barangay Sawata, Asuncion, Davao del Norte",
            "Barangay Sawata, City of San Isidro, Davao del Norte",
            "Barangay Sawata, San Isidro,, Davao del Norte",
            "Sawata, San Isidro, Davao del Norte",
            "Municipality of San Isidro City, Davao del Norte",
            "Municipality of San Isidro, City of Davao del Norte",
            "Municipality of San/Isidro, Davao del Norte",
            "City of San Isidro, Davao del Norte",
            "Municipality of San Isidro, Davao del Sur",
        ):
            with self.subTest(query=query):
                result = await psgc.resolve_ph_location(query)
                self.assertFalse(result["matched"])

    async def test_unverified_edition(self):
        with patch.dict(psgc._load_index().metadata, edition="other"):
            for query in (_MUNICIPALITY, _BARANGAY):
                result = await psgc.resolve_ph_location(query)
                self.assertFalse(result["matched"])
