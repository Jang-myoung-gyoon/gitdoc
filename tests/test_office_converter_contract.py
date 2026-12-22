"""Product side of the office converter contract: the same cases on the soffice double."""

import copy
import unittest

from qa.engine_contracts.office_converter import (
    SYNTHETIC_SOFFICE, expected, load_contract, mismatches, observe, office_converter_double,
)


class OfficeConverterDoubleContractTests(unittest.TestCase):
    def test_contract_cases_match_on_the_double(self):
        with office_converter_double() as converter:
            for case in load_contract()["cases"]:
                with self.subTest(case=case["id"]):
                    self.assertEqual(observe(case), expected(case))
        self.assertEqual(converter.unsupported, [])
        self.assertEqual({call.command for call in converter.calls}, {SYNTHETIC_SOFFICE})

    def test_a_double_that_loses_content_fails_the_round_trip_cases(self):
        cases = load_contract()["cases"]
        with office_converter_double(lossy=True):
            failed = mismatches(cases)
        self.assertEqual(failed, [case["id"] for case in cases if case["expect"]["outcome"] == "ok"])

    def test_a_mutated_contract_fails_on_the_case_it_changes(self):
        cases = copy.deepcopy(load_contract()["cases"])
        mutated = next(case for case in cases if case["id"] == "xlsx-ods-cell")
        mutated["expect"]["content"] = {"Sheet1": {"A1": "변이된 기대값"}}
        with office_converter_double():
            self.assertEqual(mismatches(cases), ["xlsx-ods-cell"])


if __name__ == "__main__":
    unittest.main()
