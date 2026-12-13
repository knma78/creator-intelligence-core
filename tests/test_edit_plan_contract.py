from __future__ import annotations

import unittest

from production.edit_plan import EDIT_PLAN_SCHEMA_VERSION
from production.ffmpeg_renderer import (
    SUPPORTED_EDIT_PLAN_SCHEMA_VERSIONS,
    validate_edit_plan,
)


class EditPlanContractTests(unittest.TestCase):
    def _plan(self, version: str) -> dict:
        return {
            "schema_version": version,
            "source_video_path": "input.mp4",
            "segments": [
                {
                    "source_start_seconds": 1.0,
                    "source_end_seconds": 3.5,
                }
            ],
        }

    def test_renderer_accepts_current_producer_schema(self) -> None:
        plan = self._plan(EDIT_PLAN_SCHEMA_VERSION)

        self.assertIs(validate_edit_plan(plan), plan)
        self.assertIn(
            EDIT_PLAN_SCHEMA_VERSION,
            SUPPORTED_EDIT_PLAN_SCHEMA_VERSIONS,
        )

    def test_renderer_keeps_legacy_schema_compatible(self) -> None:
        plan = self._plan("1.0")

        self.assertIs(validate_edit_plan(plan), plan)

    def test_renderer_rejects_unknown_schema(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unsupported edit plan schema"):
            validate_edit_plan(self._plan("99.0"))

    def test_renderer_rejects_invalid_segment_bounds(self) -> None:
        plan = self._plan(EDIT_PLAN_SCHEMA_VERSION)
        plan["segments"][0]["source_end_seconds"] = 0.5

        with self.assertRaisesRegex(ValueError, "positive source range"):
            validate_edit_plan(plan)


if __name__ == "__main__":
    unittest.main()
