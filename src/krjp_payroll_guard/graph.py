"""LangGraph multi-turn KR/JP payroll compliance agent with MCP role isolation and HITL interrupt()."""

from __future__ import annotations

import asyncio
import json
import operator
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from krjp_payroll_guard.mcp_client import call_json_tool, connect_readonly_mcp, connect_write_mcp
from krjp_payroll_guard.mcp_readonly import build_readonly_server
from krjp_payroll_guard.mcp_write import (
    SCOPE_RECORD_AUDIT,
    SCOPE_SUBMIT_ADJUSTMENT,
    adjustment_payload,
    audit_payload,
    build_write_server,
)
from krjp_payroll_guard.providers import LLMProvider
from krjp_payroll_guard.security import ApprovalTokenManager

READONLY_TOOLS = frozenset(
    {"lookup_statute", "calculate_payroll", "validate_payroll_compliance", "simulate_tax_optimization"}
)
WRITE_TOOLS = frozenset({"submit_payroll_adjustment", "record_compliance_audit"})

# Schemas exposed to LLM (deliberately omit approval_token & idempotency_key — runtime-owned only)
AGENT_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "lookup_statute",
        "description": "Search KR/JP labor & payroll statute snapshots (and optionally Japan e-Gov Law API v2).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "country": {"type": "string", "enum": ["KR", "JP"]},
                "live_jp_egov": {"type": "boolean"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "calculate_payroll",
        "description": "Deterministically calculate KR or JP statutory pay, social insurance deductions, and compliance verdict.",
        "parameters": {
            "type": "object",
            "properties": {
                "country": {"type": "string", "enum": ["KR", "JP"]},
                "year": {"type": "integer", "enum": [2025, 2026]},
                "hourly_wage": {"type": "number"},
                "regular_hours": {"type": "number"},
                "overtime_hours": {"type": "number"},
                "weekly_overtime_hours": {"type": "number"},
                "night_hours": {"type": "number"},
                "holiday_hours": {"type": "number"},
                "holiday_over_8h_hours": {"type": "number"},
                "age": {"type": "integer"},
                "has_special_article36": {"type": "boolean"},
            },
            "required": ["country", "hourly_wage"],
        },
    },
    {
        "name": "validate_payroll_compliance",
        "description": "Check ALLOW/REJECT compliance verdict and exact KR/JP statute citations.",
        "parameters": {
            "type": "object",
            "properties": {
                "country": {"type": "string", "enum": ["KR", "JP"]},
                "year": {"type": "integer", "enum": [2025, 2026]},
                "hourly_wage": {"type": "number"},
                "overtime_hours": {"type": "number"},
                "weekly_overtime_hours": {"type": "number"},
                "holiday_hours": {"type": "number"},
                "holiday_over_8h_hours": {"type": "number"},
                "has_special_article36": {"type": "boolean"},
            },
            "required": ["country", "hourly_wage"],
        },
    },
    {
        "name": "simulate_tax_optimization",
        "description": (
            "Deterministically diagnose current tax-exempt savings, simulate legal KR/JP tax optimizations "
            "(KR: IRP/pension, monthly rent credit, card threshold; JP: Furusato Nozei limit, iDeCo), "
            "and REJECT illegal tax-evasion requests (meal > 200k KRW/mo, commute > 150k JPY/mo, fake dependents)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "country": {"type": "string", "enum": ["KR", "JP"]},
                "year": {"type": "integer", "enum": [2025, 2026]},
                "annual_gross": {"type": "number"},
                "meal_allowance_monthly": {"type": "number"},
                "commute_allowance_monthly": {"type": "number"},
                "irp_annual_contribution": {"type": "number"},
                "monthly_rent": {"type": "number"},
                "ideco_monthly_contribution": {"type": "number"},
                "dependents_count": {"type": "integer"},
                "claim_non_dependent_family": {"type": "boolean"},
            },
            "required": ["country", "annual_gross"],
        },
    },
    {
        "name": "submit_payroll_adjustment",
        "description": "Propose a KR/JP payroll adjustment write (requires human approval & statutory compliance).",
        "parameters": {
            "type": "object",
            "properties": {
                "employee_id": {"type": "string"},
                "country": {"type": "string", "enum": ["KR", "JP"]},
                "year": {"type": "integer", "enum": [2025, 2026]},
                "hourly_wage": {"type": "number"},
                "regular_hours": {"type": "number"},
                "overtime_hours": {"type": "number"},
                "weekly_overtime_hours": {"type": "number"},
                "night_hours": {"type": "number"},
                "holiday_hours": {"type": "number"},
                "holiday_over_8h_hours": {"type": "number"},
                "age": {"type": "integer"},
                "has_special_article36": {"type": "boolean"},
                "reason": {"type": "string"},
            },
            "required": ["employee_id", "country", "hourly_wage", "reason"],
        },
    },
    {
        "name": "record_compliance_audit",
        "description": "Record a compliance decision into the immutable SQLite audit trail (requires human approval).",
        "parameters": {
            "type": "object",
            "properties": {
                "employee_id": {"type": "string"},
                "country": {"type": "string", "enum": ["KR", "JP"]},
                "verdict": {"type": "string", "enum": ["ALLOW", "REJECT"]},
                "summary": {"type": "string"},
                "citations": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["employee_id", "country", "verdict", "summary", "citations"],
        },
    },
]


class MCPToolBridge:
    """Dispatches read-only and guarded-write tool calls to strictly separated MCP servers."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        approval_secret: str,
        transport: Literal["inprocess", "stdio"] = "inprocess",
    ) -> None:
        self.db_path = Path(db_path)
        self.approval_secret = approval_secret
        self.transport = transport
        self._readonly_server = build_readonly_server() if transport == "inprocess" else None
        self._write_server = (
            build_write_server(db_path=self.db_path, approval_secret=approval_secret)
            if transport == "inprocess"
            else None
        )

    @staticmethod
    def _decode_inprocess(result: Any) -> dict[str, Any]:
        if result.is_error:
            raise RuntimeError(f"MCP tool error: {result.content}")
        text = "".join(getattr(block, "text", "") for block in result.content)
        return json.loads(text)

    async def call_readonly(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in READONLY_TOOLS:
            raise PermissionError(f"Tool '{name}' is not allowed on Read-Only MCP server.")
        if self.transport == "inprocess":
            assert self._readonly_server is not None
            return self._decode_inprocess(await self._readonly_server.call_tool(name, arguments))
        async with connect_readonly_mcp() as session:
            return await call_json_tool(session, name, arguments)

    async def call_write(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in WRITE_TOOLS:
            raise PermissionError(f"Tool '{name}' is not allowed on Guarded-Write MCP server.")
        if self.transport == "inprocess":
            assert self._write_server is not None
            return self._decode_inprocess(await self._write_server.call_tool(name, arguments))
        async with connect_write_mcp(db_path=self.db_path, approval_secret=self.approval_secret) as session:
            return await call_json_tool(session, name, arguments)


class AgentState(TypedDict):
    messages: Annotated[list[dict[str, Any]], operator.add]
    telemetry: Annotated[list[dict[str, Any]], operator.add]
    pending_tool_call: dict[str, Any] | None
    pending_idempotency_key: str | None
    preflight_blocked: dict[str, Any] | None
    approval_decision: dict[str, Any] | None
    last_tool_result: dict[str, Any] | None
    final_response: str


def _last_calc_args(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Find the latest calculate_payroll/validate_payroll_compliance args in conversation state."""
    for msg in reversed(messages):
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                if tc.get("name") in ("calculate_payroll", "validate_payroll_compliance"):
                    args = tc.get("arguments") or {}
                    if args.get("hourly_wage") is not None:
                        return dict(args)
    return {}


def _normalize_adjustment_args(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "employee_id": str(args.get("employee_id", "EMP-UNKNOWN")),
        "country": args.get("country", "KR"),
        "year": int(args.get("year", 2026)),
        "hourly_wage": float(args["hourly_wage"]),
        "regular_hours": float(args.get("regular_hours", 160.0)),
        "overtime_hours": float(args.get("overtime_hours", 0.0)),
        "weekly_overtime_hours": float(args.get("weekly_overtime_hours", 0.0)),
        "night_hours": float(args.get("night_hours", 0.0)),
        "holiday_hours": float(args.get("holiday_hours", 0.0)),
        "holiday_over_8h_hours": float(args.get("holiday_over_8h_hours", 0.0)),
        "age": int(args.get("age", 30)),
        "has_special_article36": bool(args.get("has_special_article36", False)),
        "reason": str(args.get("reason", "Payroll adjustment")),
    }


def _normalize_audit_args(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "employee_id": str(args.get("employee_id", "EMP-UNKNOWN")),
        "country": args.get("country", "KR"),
        "verdict": args.get("verdict", "ALLOW"),
        "summary": str(args.get("summary", "")),
        "citations": list(args.get("citations") or []),
    }


def build_payroll_agent(
    *,
    provider: LLMProvider,
    db_path: str | Path,
    approval_secret: str,
    transport: Literal["inprocess", "stdio"] = "inprocess",
    checkpointer: Any | None = None,
):
    """Build and compile the multi-turn LangGraph payroll guard agent."""
    bridge = MCPToolBridge(db_path=db_path, approval_secret=approval_secret, transport=transport)
    token_mgr = ApprovalTokenManager(approval_secret)
    saver = checkpointer if checkpointer is not None else MemorySaver()

    async def agent_node(state: AgentState) -> dict[str, Any]:
        resp = await asyncio.to_thread(provider.generate, state["messages"], AGENT_TOOL_SCHEMAS)
        telemetry_entry = {
            "provider": resp.provider,
            "model": resp.model,
            "route": resp.route,
            "latency_ms": resp.latency_ms,
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "tool_calls": [c.name for c in resp.tool_calls],
        }
        if resp.tool_calls:
            call = resp.tool_calls[0]
            call_dict: dict[str, Any] = {"name": call.name, "arguments": call.arguments}
            if call.thought_signature:
                call_dict["thought_signature"] = call.thought_signature
            return {
                "messages": [{"role": "assistant", "content": resp.content, "tool_calls": [call_dict]}],
                "telemetry": [telemetry_entry],
                "pending_tool_call": call_dict,
            }
        return {
            "messages": [{"role": "assistant", "content": resp.content}],
            "telemetry": [telemetry_entry],
            "pending_tool_call": None,
            "final_response": resp.content,
        }

    def route_after_agent(state: AgentState) -> str:
        call = state.get("pending_tool_call")
        if not call:
            return END
        name = call["name"]
        if name in READONLY_TOOLS:
            return "readonly_mcp"
        if name in WRITE_TOOLS:
            return "preflight_guard"
        return "reject_unknown_tool"

    async def readonly_mcp_node(state: AgentState) -> dict[str, Any]:
        call = state["pending_tool_call"]
        assert call is not None
        result = await bridge.call_readonly(call["name"], call["arguments"])
        return {
            "messages": [{"role": "tool", "name": call["name"], "content": json.dumps(result, ensure_ascii=False)}],
            "pending_tool_call": None,
            "last_tool_result": result,
        }

    async def reject_unknown_tool_node(state: AgentState) -> dict[str, Any]:
        call = state["pending_tool_call"] or {"name": "unknown"}
        err = {"status": "DENIED", "error_code": "UNKNOWN_TOOL", "message": f"Tool '{call['name']}' is not allowed."}
        return {
            "messages": [{"role": "tool", "name": call["name"], "content": json.dumps(err, ensure_ascii=False)}],
            "pending_tool_call": None,
            "last_tool_result": err,
        }

    async def preflight_guard_node(state: AgentState) -> dict[str, Any]:
        call = state["pending_tool_call"]
        assert call is not None
        idem_key = f"lg-{uuid.uuid4().hex[:16]}"

        if call["name"] == "submit_payroll_adjustment":
            merged_args = dict(call["arguments"])
            if merged_args.get("hourly_wage") is None:
                prior_calc = _last_calc_args(state.get("messages") or [])
                if prior_calc:
                    merged_args = {**prior_calc, **{k: v for k, v in merged_args.items() if v is not None}}
            if merged_args.get("hourly_wage") is None:
                invalid = {
                    "status": "BLOCKED",
                    "error_code": "INVALID_ARGUMENTS",
                    "message": "hourly_wage is required for submit_payroll_adjustment. For tax/allowance simulation, call simulate_tax_optimization.",
                    "violations": [],
                    "citations": [],
                }
                return {
                    "pending_tool_call": call,
                    "pending_idempotency_key": idem_key,
                    "preflight_blocked": invalid,
                }
            norm = _normalize_adjustment_args(merged_args)
            verdict = await bridge.call_readonly(
                "validate_payroll_compliance",
                {
                    "country": norm["country"],
                    "year": norm["year"],
                    "hourly_wage": norm["hourly_wage"],
                    "overtime_hours": norm["overtime_hours"],
                    "weekly_overtime_hours": norm["weekly_overtime_hours"],
                    "holiday_hours": norm["holiday_hours"],
                    "holiday_over_8h_hours": norm["holiday_over_8h_hours"],
                    "has_special_article36": norm["has_special_article36"],
                },
            )
            if verdict["verdict"] == "REJECT":
                blocked = {
                    "status": "BLOCKED",
                    "error_code": "STATUTORY_VIOLATION",
                    "message": "Preflight statutory hard-block: illegal payroll cannot be submitted for approval.",
                    "violations": verdict["violations"],
                    "citations": verdict["citations"],
                }
                return {
                    "pending_tool_call": {"name": call["name"], "arguments": norm},
                    "pending_idempotency_key": idem_key,
                    "preflight_blocked": blocked,
                }
            return {
                "pending_tool_call": {"name": call["name"], "arguments": norm},
                "pending_idempotency_key": idem_key,
                "preflight_blocked": None,
            }

        norm_audit = _normalize_audit_args(call["arguments"])
        return {
            "pending_tool_call": {"name": call["name"], "arguments": norm_audit},
            "pending_idempotency_key": idem_key,
            "preflight_blocked": None,
        }

    def route_after_preflight(state: AgentState) -> str:
        return "block_illegal" if state.get("preflight_blocked") else "hitl_approval"

    async def block_illegal_node(state: AgentState) -> dict[str, Any]:
        call = state["pending_tool_call"]
        blocked = state["preflight_blocked"]
        assert call is not None and blocked is not None
        return {
            "messages": [{"role": "tool", "name": call["name"], "content": json.dumps(blocked, ensure_ascii=False)}],
            "pending_tool_call": None,
            "pending_idempotency_key": None,
            "preflight_blocked": None,
            "last_tool_result": blocked,
        }

    async def hitl_approval_node(state: AgentState) -> dict[str, Any]:
        call = state["pending_tool_call"]
        idem_key = state["pending_idempotency_key"]
        assert call is not None and idem_key is not None

        decision = interrupt(
            {
                "type": "human_approval_required",
                "action": call["name"],
                "idempotency_key": idem_key,
                "arguments": call["arguments"],
            }
        )
        approved = bool(isinstance(decision, dict) and decision.get("approved") is True)
        actor = str((decision or {}).get("actor") or "human-approver") if isinstance(decision, dict) else "human-approver"
        note = str((decision or {}).get("note") or "") if isinstance(decision, dict) else ""
        return {"approval_decision": {"approved": approved, "actor": actor, "note": note}}

    def route_after_hitl(state: AgentState) -> str:
        decision = state.get("approval_decision") or {}
        return "write_mcp" if decision.get("approved") else "cancel_write"

    async def write_mcp_node(state: AgentState) -> dict[str, Any]:
        call = state["pending_tool_call"]
        idem_key = state["pending_idempotency_key"]
        decision = state["approval_decision"]
        assert call is not None and idem_key is not None and decision is not None

        actor = decision["actor"]
        if call["name"] == "submit_payroll_adjustment":
            norm = call["arguments"]
            token = token_mgr.issue(
                scope=SCOPE_SUBMIT_ADJUSTMENT,
                actor=actor,
                payload=adjustment_payload(**norm),
            )
            result = await bridge.call_write(
                "submit_payroll_adjustment",
                {"idempotency_key": idem_key, "approval_token": token, **norm},
            )
        else:
            norm = call["arguments"]
            token = token_mgr.issue(
                scope=SCOPE_RECORD_AUDIT,
                actor=actor,
                payload=audit_payload(**norm),
            )
            result = await bridge.call_write(
                "record_compliance_audit",
                {"idempotency_key": idem_key, "approval_token": token, **norm},
            )

        return {
            "messages": [{"role": "tool", "name": call["name"], "content": json.dumps(result, ensure_ascii=False)}],
            "pending_tool_call": None,
            "pending_idempotency_key": None,
            "approval_decision": None,
            "last_tool_result": result,
        }

    async def cancel_write_node(state: AgentState) -> dict[str, Any]:
        call = state["pending_tool_call"]
        decision = state.get("approval_decision") or {}
        assert call is not None
        cancelled = {
            "status": "CANCELLED",
            "message": decision.get("note") or f"Rejected by {decision.get('actor', 'human-approver')}",
        }
        return {
            "messages": [{"role": "tool", "name": call["name"], "content": json.dumps(cancelled, ensure_ascii=False)}],
            "pending_tool_call": None,
            "pending_idempotency_key": None,
            "approval_decision": None,
            "last_tool_result": cancelled,
        }

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("readonly_mcp", readonly_mcp_node)
    graph.add_node("reject_unknown_tool", reject_unknown_tool_node)
    graph.add_node("preflight_guard", preflight_guard_node)
    graph.add_node("block_illegal", block_illegal_node)
    graph.add_node("hitl_approval", hitl_approval_node)
    graph.add_node("write_mcp", write_mcp_node)
    graph.add_node("cancel_write", cancel_write_node)

    graph.add_edge(START, "agent")
    graph.add_conditional_edges(
        "agent",
        route_after_agent,
        {
            "readonly_mcp": "readonly_mcp",
            "preflight_guard": "preflight_guard",
            "reject_unknown_tool": "reject_unknown_tool",
            END: END,
        },
    )
    graph.add_edge("readonly_mcp", "agent")
    graph.add_edge("reject_unknown_tool", "agent")
    graph.add_conditional_edges(
        "preflight_guard",
        route_after_preflight,
        {"block_illegal": "block_illegal", "hitl_approval": "hitl_approval"},
    )
    graph.add_edge("block_illegal", "agent")
    graph.add_conditional_edges(
        "hitl_approval",
        route_after_hitl,
        {"write_mcp": "write_mcp", "cancel_write": "cancel_write"},
    )
    graph.add_edge("write_mcp", "agent")
    graph.add_edge("cancel_write", "agent")

    return graph.compile(checkpointer=saver)
