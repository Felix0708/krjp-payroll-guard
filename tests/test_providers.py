"""Tests for Mock, CLI (agy/codex/claude), Ollama providers, and ModelRouter."""

import json

from krjp_payroll_guard.providers import (
    CLIProvider,
    GeminiAPIProvider,
    MockLLMProvider,
    OllamaProvider,
    RoutedLLMProvider,
    classify_route,
    parse_json_decision,
)


def test_cli_provider_commands_for_agy_codex_claude() -> None:
    agy = CLIProvider(engine="agy", model="Gemini 4 Hydrogen")
    cmd, payload = agy.build_command_and_input("/opt/homebrew/bin/agy", "hello")
    assert cmd[:6] == [
        "/opt/homebrew/bin/agy",
        "--sandbox",
        "--disable-slash-commands",
        "--input-format",
        "stream-json",
        "--output-format",
    ]
    assert "--model" in cmd and "Gemini 4 Hydrogen" in cmd
    assert json.loads(payload)["event"] == "user"

    codex = CLIProvider(engine="codex", model="gpt-6-astra", effort="low")
    cmd_c, payload_c = codex.build_command_and_input("/usr/local/bin/codex", "hello")
    assert cmd_c[1] == "exec" and "-s" in cmd_c and "read-only" in cmd_c
    assert payload_c == "hello"

    claude = CLIProvider(engine="claude", model="sonnet", effort="medium")
    cmd_cl, _ = claude.build_command_and_input("/usr/local/bin/claude", "hello")
    assert "-p" in cmd_cl and "--tools" in cmd_cl and "--strict-mcp-config" in cmd_cl


def test_agy_stream_json_and_json_decision_parsing() -> None:
    stream = "\n".join(
        [
            json.dumps({"event": "thought", "text": "checking"}),
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "status": "SUCCESS",
                        "response": '```json\n{"action":"tool_call","tool_name":"lookup_statute","arguments":{"query":"36協定","country":"JP"}}\n```',
                    },
                }
            ),
        ]
    )
    extracted = CLIProvider.extract_agy_response(stream)
    content, calls = parse_json_decision(extracted)
    assert content == ""
    assert len(calls) == 1
    assert calls[0].name == "lookup_statute"
    assert calls[0].arguments == {"query": "36協定", "country": "JP"}


def test_ollama_provider_request_and_response_parsing() -> None:
    req = OllamaProvider.build_request_body(
        model="qwen2.5:7b",
        messages=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"name": "lookup_statute", "arguments": {"query": "최저임금"}}]},
            {"role": "user", "content": "follow up"},
        ],
        tools=[{"name": "lookup_statute", "description": "search", "parameters": {"type": "object"}}],
    )
    assert req["model"] == "qwen2.5:7b"
    assert req["tools"][0]["function"]["name"] == "lookup_statute"
    assert req["messages"][2]["tool_calls"][0]["function"]["name"] == "lookup_statute"

    # Native tool_calls response
    native = OllamaProvider.parse_response_body(
        {
            "model": "qwen2.5:7b",
            "message": {
                "content": "",
                "tool_calls": [
                    {"function": {"name": "calculate_payroll", "arguments": {"country": "KR", "hourly_wage": 15000}}}
                ],
            },
            "prompt_eval_count": 120,
            "eval_count": 35,
        },
        model="qwen2.5:7b",
        latency_ms=410.5,
    )
    assert native.tool_calls[0].name == "calculate_payroll"
    assert native.input_tokens == 120
    assert native.output_tokens == 35

    # Small 3B fallback: JSON inside content instead of native tool_calls
    fallback = OllamaProvider.parse_response_body(
        {
            "model": "qwen2.5:3b",
            "message": {
                "content": '{"action":"tool_call","tool_name":"lookup_statute","arguments":{"query":"최저임금","country":"KR"}}'
            },
            "prompt_eval_count": 90,
            "eval_count": 28,
        },
        model="qwen2.5:3b",
        latency_ms=180.0,
    )
    assert len(fallback.tool_calls) == 1
    assert fallback.tool_calls[0].name == "lookup_statute"


def test_model_router_fast_vs_strong() -> None:
    assert classify_route([{"role": "user", "content": "한국 최저임금 조문 알려줘"}]) == "fast"
    assert classify_route([{"role": "user", "content": "EMP-JP-01 급여 조정 반영해 줘"}]) == "strong"
    assert classify_route([{"role": "user", "content": "일본 특별조항 월 70시간 가능해?"}]) == "strong"

    router = RoutedLLMProvider(
        fast=MockLLMProvider(model="mock-3b-fast"),
        strong=MockLLMProvider(model="mock-7b-strong"),
    )
    r_fast = router.generate([{"role": "user", "content": "한국 최저임금 조문 알려줘"}], [])
    r_strong = router.generate([{"role": "user", "content": "EMP-KR-01 시급 15000원 급여 반영해 줘"}], [])
    assert r_fast.route == "fast" and r_fast.model == "mock-3b-fast"
    assert r_strong.route == "strong" and r_strong.model == "mock-7b-strong"


def test_gemini_api_provider_request_and_response_parsing() -> None:
    req_with_tools = GeminiAPIProvider.build_request_body(
        messages=[{"role": "user", "content": "한국 2026년 급여 계산해 줘"}],
        tools=[
            {
                "name": "calculate_payroll",
                "description": "calc",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "country": {"type": "string", "enum": ["KR", "JP"]},
                        "year": {"type": "integer", "enum": [2025, 2026]},
                    },
                    "required": ["country"],
                },
            }
        ],
    )
    decl_params = req_with_tools["tools"][0]["functionDeclarations"][0]["parameters"]
    assert decl_params["type"] == "OBJECT"
    assert decl_params["properties"]["country"]["enum"] == ["KR", "JP"]
    assert decl_params["properties"]["year"]["type"] == "INTEGER"
    assert "enum" not in decl_params["properties"]["year"]  # Gemini v1beta forbids integer enum
    assert "2026" in decl_params["properties"]["year"]["description"]

    req = GeminiAPIProvider.build_request_body(
        messages=[
            {"role": "user", "content": "한국 최저임금 알려줘"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"name": "lookup_statute", "arguments": {"query": "최저임금"}, "thought_signature": "sig-abc"}],
            },
            {"role": "tool", "name": "lookup_statute", "content": '{"local_matches": []}'},
        ],
        tools=[{"name": "lookup_statute", "description": "search", "parameters": {"type": "object"}}],
    )
    assert "tools" not in req  # After tool response, omit tools to force final answer
    assert req["contents"][1]["parts"][0]["functionCall"]["name"] == "lookup_statute"
    assert req["contents"][1]["parts"][0]["thoughtSignature"] == "sig-abc"
    assert req["contents"][2]["parts"][0]["functionResponse"]["name"] == "lookup_statute"

    parsed = GeminiAPIProvider.parse_response_body(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "functionCall": {"name": "calculate_payroll", "args": {"country": "JP", "hourly_wage": 2300}},
                                "thoughtSignature": "sig-xyz",
                            }
                        ]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 140, "candidatesTokenCount": 24},
        },
        model="gemini-2.5-flash",
        latency_ms=320.5,
    )
    assert parsed.provider == "gemini-api"
    assert parsed.tool_calls[0].name == "calculate_payroll"
    assert parsed.tool_calls[0].arguments == {"country": "JP", "hourly_wage": 2300}
    assert parsed.tool_calls[0].thought_signature == "sig-xyz"
    assert parsed.input_tokens == 140 and parsed.output_tokens == 24


def test_mock_provider_multiturn_tax_followup_inherits_prior_salary() -> None:
    provider = MockLLMProvider()
    messages = [
        {"role": "user", "content": "한국 2026년 시급 18660원, 기본 209시간, 연장 10시간, 야간 4시간 급여 계산해 줘"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "name": "calculate_payroll",
                    "arguments": {"country": "KR", "year": 2026, "hourly_wage": 18660.0, "regular_hours": 209.0},
                }
            ],
        },
        {"role": "tool", "name": "calculate_payroll", "content": '{"verdict": "ALLOW", "gross_pay": 4217160}'},
        {"role": "assistant", "content": "계산 완료"},
        {"role": "user", "content": "이 조건으로 절세 방법은?"},
    ]
    resp = provider.generate(messages, [])
    assert resp.tool_calls[0].name == "simulate_tax_optimization"
    assert resp.tool_calls[0].arguments["country"] == "KR"
    assert resp.tool_calls[0].arguments["annual_gross"] == 18660.0 * 209.0 * 12.0
