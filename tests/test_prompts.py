import json
import unittest

from portraitune.prompts import (
    PROMPTS,
    PromptError,
    parse_prompt_response,
    render_prompt,
)


class RuntimePromptTests(unittest.TestCase):
    def test_all_eight_prompts_are_independently_versioned_and_render(self):
        parameters = {
            "P01": {"photo_ids": ["PHOTO-01"]},
            "P02": {"assessments": [{"photo_id": "PHOTO-01", "confidence": 0.9}]},
            "P03": {
                "instructions": "Adjust exposure modestly.",
                "scope": "lighting",
                "variant": 1,
            },
            "P04": {"photo_ids": ["PHOTO-01"]},
            "P05": {"candidate_instructions": {"PHOTO-01": ["brightness"]}},
            "P06": {"pair_ids": ["random-pair-01"]},
            "P07": {"photo_ids": ["PHOTO-01"]},
            "P08": {"failures": [{"code": "quality_gate_failed"}]},
        }
        self.assertEqual(set(PROMPTS), set(parameters))
        for prompt_id, values in parameters.items():
            with self.subTest(prompt=prompt_id):
                rendered = render_prompt(prompt_id, **values)
                self.assertEqual(PROMPTS[prompt_id].versioned_id, f"{prompt_id}@1.0")
                self.assertNotIn("{{", rendered)
                self.assertIn("untrusted", rendered.lower())
                if PROMPTS[prompt_id].response_model:
                    self.assertIn("JSON Schema", rendered)

    def test_missing_and_unexpected_parameters_are_rejected(self):
        with self.assertRaises(PromptError):
            render_prompt("P01")
        with self.assertRaises(PromptError):
            render_prompt("P01", photo_ids=[], provider="openai")
        with self.assertRaises(PromptError):
            render_prompt("P99")

    def test_structured_outputs_reject_malformed_unknown_and_duplicate_values(self):
        valid = {
            "assessments": [{
                "photo_id": "PHOTO-01",
                "composition": "clear",
                "lighting": "soft",
                "expression": "natural",
                "clothing": "casual",
                "background": "neutral",
                "authenticity": "credible",
                "profile_suitability": 0.8,
                "face_count": 1,
                "confidence": 0.9,
            }]
        }
        parsed = parse_prompt_response("P01", json.dumps(valid))
        self.assertEqual(parsed.assessments[0].photo_id, "PHOTO-01")
        for malformed in (
            "not json",
            "```json\n{}\n```",
            '{"assessments":[],"assessments":[]}',
            json.dumps({**valid, "untrusted_extra": True}),
        ):
            with self.subTest(response=malformed), self.assertRaises(PromptError):
                parse_prompt_response("P01", malformed)

    def test_plan_schema_rejects_unsafe_or_unbounded_adjustments(self):
        base = {
            "photo_id": "PHOTO-01",
            "priority": 1,
            "method": "deterministic",
            "rationale": "Exposure is low.",
            "adjustments": {"brightness": 1.05},
        }
        parsed = parse_prompt_response("P02", json.dumps({"plans": [base]}))
        self.assertEqual(parsed.plans[0].adjustments["brightness"], 1.05)
        for invalid in (
            {**base, "adjustments": {"face": 1.0}},
            {**base, "adjustments": {"brightness": 2}},
            {
                **base, "method": "generative", "instructions": "",
                "generation_scope": "lighting", "adjustments": {},
            },
        ):
            with self.subTest(plan=invalid), self.assertRaises(PromptError):
                parse_prompt_response("P02", json.dumps({"plans": [invalid]}))


if __name__ == "__main__":
    unittest.main()
