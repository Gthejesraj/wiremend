from __future__ import annotations

from wiremend.runtime.models import BehaviorComparison, ReplayResult


def compare_behavior(
    before: ReplayResult,
    after: ReplayResult,
    *,
    expected_error_contains: str | None = None,
) -> BehaviorComparison:
    before_failed = before.failed
    after_succeeded = after.status_code is not None and 200 <= after.status_code < 400
    error_removed = True
    if expected_error_contains:
        before_text = str(before.body or before.error or "")
        after_text = str(after.body or after.error or "")
        error_removed = (
            expected_error_contains in before_text
            and expected_error_contains not in after_text
        )
    behavior_improved = before_failed and after_succeeded and error_removed
    explanation = (
        "Observed failure reproduced and removed."
        if behavior_improved
        else "Replay did not show the observed failure being removed."
    )
    return BehaviorComparison(
        before_status=before.status_code,
        after_status=after.status_code,
        before_failed=before_failed,
        after_succeeded=after_succeeded,
        error_removed=error_removed,
        behavior_improved=behavior_improved,
        explanation=explanation,
    )
