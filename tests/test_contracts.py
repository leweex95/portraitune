import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from portraitune.contracts import CONTRACTS


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "contracts"
SCHEMAS = ROOT / "schemas" / "v1"


class ContractCompatibilityTests(unittest.TestCase):
    def test_committed_schemas_match_canonical_pydantic_models(self):
        for name, model in CONTRACTS.items():
            with self.subTest(contract=name):
                actual = json.loads((SCHEMAS / f"{name}.schema.json").read_text())
                expected = model.model_json_schema()
                expected["$schema"] = "https://json-schema.org/draft/2020-12/schema"
                self.assertEqual(actual, expected)

    def test_v1_compatibility_fixtures_remain_valid(self):
        for path in FIXTURES.glob("*.v1.json"):
            model = CONTRACTS[path.name.removesuffix(".v1.json")]
            with self.subTest(fixture=path.name):
                model.model_validate_json(path.read_text(encoding="utf-8"))

    def test_contract_version_and_unknown_values_fail_explicitly(self):
        data = json.loads((FIXTURES / "execution.v1.json").read_text())
        data["status"] = "silently-substituted"
        with self.assertRaises(ValidationError):
            CONTRACTS["execution"].model_validate(data)
        data["status"] = "completed"
        data["schema_version"] = "2.0"
        with self.assertRaises(ValidationError):
            CONTRACTS["execution"].model_validate(data)


if __name__ == "__main__":
    unittest.main()
