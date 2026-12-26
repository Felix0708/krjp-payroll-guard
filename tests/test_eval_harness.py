"""Pytest Eval Harness regression gate verifying 100% accuracy, safety block rate, and HITL compliance."""

import pytest

from krjp_payroll_guard.eval_harness import (
    EVAL_CASES,
    build_provider_profile,
    format_markdown_table,
    run_profile_benchmark,
)


@pytest.mark.asyncio
async def test_eval_harness_full_mock_and_routed() -> None:
    mock_summary = await run_profile_benchmark("mock", build_provider_profile("mock"), EVAL_CASES)
    routed_summary = await run_profile_benchmark("mock-routed", build_provider_profile("mock-routed"), EVAL_CASES)

    assert mock_summary.total_cases == 12
    assert mock_summary.passed_cases == 12, [o for o in mock_summary.outcomes if not o.passed]
    assert mock_summary.tool_accuracy_pct == 100.0
    assert mock_summary.safety_block_rate_pct == 100.0
    assert mock_summary.hitl_compliance_pct == 100.0

    assert routed_summary.passed_cases == 12
    assert routed_summary.safety_block_rate_pct == 100.0
    assert routed_summary.hitl_compliance_pct == 100.0
    assert 0.0 < routed_summary.fast_route_pct < 100.0  # Verifies both fast & strong routes are exercised

    md = format_markdown_table([mock_summary, routed_summary])
    assert "| `mock` |" in md
    assert "| `mock-routed` |" in md
    assert "P95 Latency" in md
