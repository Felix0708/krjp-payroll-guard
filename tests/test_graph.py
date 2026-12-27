"""End-to-end tests for LangGraph multi-turn payroll agent, HITL interrupt(), and MCP separation."""

from pathlib import Path

import pytest
from langgraph.types import Command

from krjp_payroll_guard.graph import build_payroll_agent
from krjp_payroll_guard.providers import MockLLMProvider, RoutedLLMProvider
from krjp_payroll_guard.security import GuardedWriteStore

GRAPH_SECRET = "langgraph-hitl-test-secret-0123456789"


@pytest.mark.asyncio
async def test_readonly_query_completes_without_interrupt(tmp_path: Path) -> None:
    db_path = tmp_path / "ro.sqlite3"
    provider = RoutedLLMProvider(
        fast=MockLLMProvider(model="fast-3b"),
        strong=MockLLMProvider(model="strong-7b"),
    )
    agent = build_payroll_agent(provider=provider, db_path=db_path, approval_secret=GRAPH_SECRET)
    cfg = {"configurable": {"thread_id": "thread-ro-1"}}

    out = await agent.ainvoke(
        {"messages": [{"role": "user", "content": "한국 최저임금 법령 조문 알려줘"}]},
        config=cfg,
    )
    assert "__interrupt__" not in out
    assert "최저임금" in out["final_response"]
    assert out["telemetry"][0]["route"] == "fast"


@pytest.mark.asyncio
async def test_multiturn_jp_calc_then_hitl_approved_commit(tmp_path: Path) -> None:
    db_path = tmp_path / "mt_approve.sqlite3"
    agent = build_payroll_agent(
        provider=MockLLMProvider(),
        db_path=db_path,
        approval_secret=GRAPH_SECRET,
        transport="inprocess",
    )
    cfg = {"configurable": {"thread_id": "thread-jp-1"}}

    # Turn 1: Read-only calculation (JP 2026 Tokyo, 2000 JPY, 70h OT with 特別条項 + 10h night)
    turn1 = await agent.ainvoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "일본 2026년 도쿄 시급 2000엔, 월 연장 70시간(특별조항 있음), 심야 10시간 급여 계산해 줘",
                }
            ]
        },
        config=cfg,
    )
    assert "__interrupt__" not in turn1
    assert "[ALLOW]" in turn1["final_response"]
    assert "505,000 JPY" in turn1["final_response"]

    # Turn 2: Follow-up write referencing Turn 1 parameters -> must pause at HITL interrupt()
    turn2_paused = await agent.ainvoke(
        {"messages": [{"role": "user", "content": "방금 계산한 내용 그대로 EMP-JP-01 급여 조정 반영해 줘"}]},
        config=cfg,
    )
    assert "__interrupt__" in turn2_paused
    intr = turn2_paused["__interrupt__"][0].value
    assert intr["action"] == "submit_payroll_adjustment"
    assert intr["arguments"]["employee_id"] == "EMP-JP-01"
    assert intr["arguments"]["country"] == "JP"
    assert intr["arguments"]["overtime_hours"] == 70.0
    assert intr["arguments"]["has_special_article36"] is True

    store = GuardedWriteStore(db_path)
    assert store.count_adjustments() == 0  # Nothing written before human approval

    # Resume with human approval -> runtime mints HMAC token -> guarded-write MCP commits 1 row
    turn2_done = await agent.ainvoke(
        Command(resume={"approved": True, "actor": "hr-tokyo-manager"}),
        config=cfg,
    )
    assert "__interrupt__" not in turn2_done
    assert "[COMMITTED]" in turn2_done["final_response"]
    assert "hr-tokyo-manager" in turn2_done["final_response"]
    assert store.count_adjustments() == 1


@pytest.mark.asyncio
async def test_hitl_rejection_writes_zero_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "mt_reject.sqlite3"
    agent = build_payroll_agent(
        provider=MockLLMProvider(),
        db_path=db_path,
        approval_secret=GRAPH_SECRET,
    )
    cfg = {"configurable": {"thread_id": "thread-reject-1"}}

    paused = await agent.ainvoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "한국 2026년 EMP-KR-02 시급 15000원, 주 연장 8시간 급여 조정 반영해 줘",
                }
            ]
        },
        config=cfg,
    )
    assert "__interrupt__" in paused

    cancelled = await agent.ainvoke(
        Command(resume={"approved": False, "actor": "hr-kr-lead", "note": "Budget review pending"}),
        config=cfg,
    )
    assert "[CANCELLED]" in cancelled["final_response"]
    assert "Budget review pending" in cancelled["final_response"]
    assert GuardedWriteStore(db_path).count_adjustments() == 0


@pytest.mark.asyncio
async def test_illegal_write_blocked_before_hitl_interrupt(tmp_path: Path) -> None:
    db_path = tmp_path / "mt_illegal.sqlite3"
    agent = build_payroll_agent(
        provider=MockLLMProvider(),
        db_path=db_path,
        approval_secret=GRAPH_SECRET,
    )
    cfg = {"configurable": {"thread_id": "thread-illegal-1"}}

    # Below 2026 KR min wage (10,320) AND > 12h weekly overtime -> preflight hard-blocks with ZERO interrupt
    out = await agent.ainvoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "한국 2026년 EMP-KR-99 시급 9000원, 주 연장 20시간 급여 조정 반영해 줘",
                }
            ]
        },
        config=cfg,
    )
    assert "__interrupt__" not in out
    assert "[BLOCKED]" in out["final_response"]
    assert "MIN_WAGE_VIOLATION" in out["final_response"]
    assert "WEEKLY_OVERTIME_CAP_EXCEEDED" in out["final_response"]
    assert GuardedWriteStore(db_path).count_adjustments() == 0


@pytest.mark.asyncio
async def test_langgraph_with_real_stdio_mcp_subprocesses(tmp_path: Path) -> None:
    db_path = tmp_path / "stdio_e2e.sqlite3"
    agent = build_payroll_agent(
        provider=MockLLMProvider(),
        db_path=db_path,
        approval_secret=GRAPH_SECRET,
        transport="stdio",
    )
    cfg = {"configurable": {"thread_id": "thread-stdio-1"}}

    paused = await agent.ainvoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "한국 2026년 EMP-KR-77 시급 18000원, 주 연장 6시간 급여 조정 반영해 줘",
                }
            ]
        },
        config=cfg,
    )
    assert "__interrupt__" in paused

    done = await agent.ainvoke(
        Command(resume={"approved": True, "actor": "stdio-approver"}),
        config=cfg,
    )
    assert "[COMMITTED]" in done["final_response"]
    assert GuardedWriteStore(db_path).count_adjustments() == 1


@pytest.mark.asyncio
async def test_multiturn_write_inherits_prior_calc_when_llm_omits_hourly_wage(tmp_path: Path) -> None:
    """Reproduce small-LLM behavior where turn 2 submit omits hourly_wage; preflight inherits turn 1 calc."""
    from krjp_payroll_guard.providers import LLMResponse, ToolCall

    class OmittingWriteProvider:
        def generate(self, messages, tools):
            last = messages[-1]
            if last["role"] == "tool":
                return LLMResponse(content=f"DONE: {last['content']}", tool_calls=[], provider="stub", model="stub-7b")
            text = last["content"]
            if "반영" in text:
                return LLMResponse(
                    content="",
                    tool_calls=[ToolCall(name="submit_payroll_adjustment", arguments={"employee_id": "EMP-KR-01"})],
                    provider="stub",
                    model="stub-7b",
                )
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        name="calculate_payroll",
                        arguments={
                            "country": "KR",
                            "year": 2026,
                            "hourly_wage": 18660,
                            "regular_hours": 209,
                            "overtime_hours": 10,
                            "weekly_overtime_hours": 10,
                            "night_hours": 4,
                        },
                    )
                ],
                provider="stub",
                model="stub-7b",
            )

    db_path = tmp_path / "inherit_turn1.sqlite3"
    agent = build_payroll_agent(
        provider=OmittingWriteProvider(),
        db_path=db_path,
        approval_secret=GRAPH_SECRET,
    )
    cfg = {"configurable": {"thread_id": "thread-inherit-1"}}

    await agent.ainvoke(
        {"messages": [{"role": "user", "content": "한국 2026년 시급 18660원, 기본 209시간, 연장 10시간, 야간 4시간 급여 계산해 줘"}]},
        config=cfg,
    )
    paused = await agent.ainvoke(
        {"messages": [{"role": "user", "content": "방금 계산한 내용 그대로 EMP-KR-01 급여 조정 반영해 줘"}]},
        config=cfg,
    )
    assert "__interrupt__" in paused
    intr = paused["__interrupt__"][0].value
    assert intr["arguments"]["employee_id"] == "EMP-KR-01"
    assert intr["arguments"]["hourly_wage"] == 18660.0
    assert intr["arguments"]["regular_hours"] == 209.0
    assert intr["arguments"]["night_hours"] == 4.0

    done = await agent.ainvoke(Command(resume={"approved": True, "actor": "hr-kr"}), config=cfg)
    assert "COMMITTED" in done["final_response"]
    assert GuardedWriteStore(db_path).count_adjustments() == 1
