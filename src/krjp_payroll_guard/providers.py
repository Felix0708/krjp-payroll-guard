"""Unified LLM Provider abstraction: Mock (CI), Official CLI (agy/codex/claude), Ollama, and ModelRouter."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, Field

CLIEngine = Literal["agy", "codex", "claude"]


class ProviderError(RuntimeError):
    """Structured error raised when an LLM provider fails."""

    def __init__(self, provider: str, code: str, message: str) -> None:
        super().__init__(f"[{provider}:{code}] {message}")
        self.provider = provider
        self.code = code
        self.message = message


class ToolCall(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    thought_signature: str | None = None


class LLMResponse(BaseModel):
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    provider: str
    model: str
    route: Literal["direct", "fast", "strong"] = "direct"
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0


class LLMProvider(Protocol):
    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse: ...


def _estimate_tokens(text: str) -> int:
    # ponytail: lightweight char-based estimate for providers that do not return token counts (Mock/CLI)
    return max(1, len(text) // 3)


def _get_cli_env() -> dict[str, str]:
    env = dict(os.environ)
    home = Path.home()
    extra = [
        str(home / ".gemini/antigravity/bin"),
        str(home / ".local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    current = env.get("PATH", "")
    env["PATH"] = ":".join(extra) + (f":{current}" if current else "")
    return env


def check_cli_status(engine: CLIEngine) -> dict[str, Any]:
    """Check whether an official local CLI (`agy`, `codex`, `claude`) is installed and signed in."""
    env = _get_cli_env()
    binary = shutil.which(engine, path=env["PATH"])
    if not binary:
        return {"engine": engine, "installed": False, "ready": False, "detail": "not_installed"}

    args_map: dict[CLIEngine, list[str]] = {
        "agy": ["models"],
        "codex": ["login", "status"],
        "claude": ["auth", "status", "--json"],
    }
    try:
        res = subprocess.run(
            [binary, *args_map[engine]],
            env=env,
            text=True,
            capture_output=True,
            timeout=15 if engine == "agy" else 5,
        )
        if engine == "agy":
            models = [line.split("\t", 1)[0].strip() for line in res.stdout.splitlines() if "\t" in line]
            return {"engine": engine, "installed": True, "ready": bool(models), "models": models}
        if engine == "claude":
            data = json.loads(res.stdout or "{}")
            return {"engine": engine, "installed": True, "ready": bool(data.get("loggedIn", False))}
        return {"engine": engine, "installed": True, "ready": res.returncode == 0}
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"engine": engine, "installed": True, "ready": False, "detail": str(exc)}


def parse_json_decision(raw_text: str) -> tuple[str, list[ToolCall]]:
    """Parse structured JSON tool-call decision from CLI or small-model text output."""
    text = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidate = fence.group(1) if fence else text

    # Fallback: locate outermost JSON object
    if not candidate.startswith("{"):
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            candidate = candidate[start : end + 1]

    try:
        obj = json.loads(candidate)
    except ValueError:
        return text, []

    if not isinstance(obj, dict):
        return text, []

    if obj.get("action") == "tool_call" and isinstance(obj.get("tool_name"), str):
        args = obj.get("arguments")
        if not isinstance(args, dict):
            args = {}
        return "", [ToolCall(name=obj["tool_name"], arguments=args)]

    if obj.get("action") == "final" and isinstance(obj.get("content"), str):
        return obj["content"].strip(), []

    # Also support bare {"tool_name": ..., "arguments": ...}
    if isinstance(obj.get("tool_name"), str):
        args = obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {}
        return "", [ToolCall(name=obj["tool_name"], arguments=args)]

    return text, []


def _format_cli_prompt(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
    tool_spec = json.dumps(tools, ensure_ascii=False, indent=2)
    history = json.dumps(messages, ensure_ascii=False, indent=2)
    return (
        "You are a KR/JP labor & payroll compliance agent. "
        "Do NOT run shell/file tools yourself; ONLY output a single strict JSON object.\n"
        "Rules:\n"
        "1. If the last message has role='user', call the appropriate MCP tool:\n"
        "   - Statute/law lookup -> lookup_statute\n"
        "   - Payroll calculation -> calculate_payroll (extract EVERY mentioned hour field: regular_hours, overtime_hours, weekly_overtime_hours, night_hours for 야간/심야/深夜, holiday_hours, holiday_over_8h_hours)\n"
        "   - Compliance check only -> validate_payroll_compliance\n"
        "   - Tax optimization / IRP / rent / credit & debit cards / insurance / housing savings / hometown donation / medical / education / ISA / NISA / Furusato / iDeCo / overseas dependents / mortgage / tax-exempt allowance (절세·식대·비과세·신용카드·체크카드·보험·청약·고향사랑·의료비·ISA·NISA·節税·生命保険·医療費·国外扶養·住宅ローン·非課税·通勤手当) -> "
        "ALWAYS call simulate_tax_optimization (even if phrased with 신청/申請) with exact numeric annual_gross (if omitted on a follow-up after payroll calculation, derive annual_gross = prior monthly gross * 12). NEVER call submit_payroll_adjustment for tax-only requests.\n"
        "   - Payroll adjustment/apply/commit request (반영/조정/등록/反映/申請) -> ALWAYS call submit_payroll_adjustment "
        "with exact extracted numeric parameters (let the MCP guard enforce statutory hard-blocks and HITL approval). "
        "For Korea weekly overtime use weekly_overtime_hours (and overtime_hours); for Japan monthly overtime use overtime_hours.\n"
        "   - Audit record request -> record_compliance_audit\n"
        "2. If the last message has role='tool', NEVER call another tool. Return action='final' with a concise grounded "
        "answer citing exact status/verdict (ALLOW/REJECT/COMMITTED/BLOCKED/CANCELLED), amounts, recommended_items, guide_tips, error codes, and statute codes from the tool output.\n"
        "Available MCP tools:\n"
        f"{tool_spec}\n\n"
        "Response format (STRICT JSON only, no markdown prose outside JSON):\n"
        '- Tool call: {"action": "tool_call", "tool_name": "<name>", "arguments": { ... }}\n'
        '- Final answer: {"action": "final", "content": "<grounded answer>"}\n\n'
        "Conversation history:\n"
        f"{history}\n"
    )


class CLIProvider:
    """Official non-interactive CLI provider supporting `agy`, `codex`, and `claude`."""

    def __init__(
        self,
        engine: CLIEngine = "agy",
        model: str | None = None,
        effort: str = "medium",
        timeout: float = 120.0,
    ) -> None:
        self.engine = engine
        self.model = (model or "").strip() or None
        self.effort = effort
        self.timeout = timeout

    def build_command_and_input(self, binary: str, prompt: str) -> tuple[list[str], str]:
        opts = ["--model", self.model] if self.model else []
        if self.engine == "codex":
            cmd = [
                binary,
                "exec",
                "--skip-git-repo-check",
                "--ephemeral",
                "--ignore-user-config",
                "-s",
                "read-only",
                *opts,
            ]
            if self.effort in ("high", "medium", "low"):
                cmd.extend(["-c", f'model_reasoning_effort="{self.effort}"'])
            return cmd + ["-"], prompt

        if self.engine == "claude":
            cmd = [
                binary,
                "-p",
                "--tools",
                "",
                "--no-session-persistence",
                "--disable-slash-commands",
                "--strict-mcp-config",
                "--effort",
                self.effort,
                *opts,
            ]
            return cmd, prompt

        # Official Antigravity CLI (`agy`) non-interactive stream-json print mode
        cmd = [
            binary,
            "--sandbox",
            "--disable-slash-commands",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            *opts,
            "-p",
            "",
        ]
        payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        return cmd, payload

    @staticmethod
    def extract_agy_response(stdout: str) -> str:
        for line in reversed(stdout.splitlines()):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("event") != "result":
                continue
            result = event.get("result")
            if isinstance(result, dict) and result.get("status") == "SUCCESS" and isinstance(result.get("response"), str):
                return result["response"].strip()
        raise ProviderError("agy", "invalid_stream_result", "No successful result event in agy stream-json output.")

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        env = _get_cli_env()
        binary = shutil.which(self.engine, path=env["PATH"])
        if not binary:
            raise ProviderError(self.engine, "not_installed", f"CLI binary '{self.engine}' not found on PATH.")

        prompt = _format_cli_prompt(messages, tools)
        cmd, stdin_payload = self.build_command_and_input(binary, prompt)
        started = time.perf_counter()
        try:
            with tempfile.TemporaryDirectory(prefix=f"krjp-cli-{self.engine}-") as tmpdir:
                proc = subprocess.run(
                    cmd,
                    env=env,
                    cwd=tmpdir,
                    input=stdin_payload,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                )
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(self.engine, "timeout", f"Timed out after {self.timeout}s") from exc
        except OSError as exc:
            raise ProviderError(self.engine, "launch_failed", str(exc)) from exc

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        stdout = (proc.stdout or "").strip()
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + "\n" + stdout).strip()
            code = "auth_error" if any(k in detail.lower() for k in ("401", "unauthorized", "not logged in")) else "cli_error"
            raise ProviderError(self.engine, code, detail[:300] or f"exit={proc.returncode}")

        raw = self.extract_agy_response(stdout) if self.engine == "agy" else stdout
        content, tool_calls = parse_json_decision(raw)
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            provider=f"cli:{self.engine}",
            model=self.model or f"{self.engine}-default",
            latency_ms=latency_ms,
            input_tokens=_estimate_tokens(prompt),
            output_tokens=_estimate_tokens(raw),
        )


class OllamaProvider:
    """Local Ollama `/api/chat` provider with native tool calling and exact token/latency metrics."""

    def __init__(
        self,
        model: str = "qwen2.5:7b",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 90.0,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @staticmethod
    def build_request_body(
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        system_msg = {
            "role": "system",
            "content": (
                "You are a KR/JP labor & payroll compliance assistant. "
                "When the user asks to look up statutes, calculate payroll, check compliance, simulate tax optimization, or apply/reflect a payroll adjustment "
                "(반영/조정/등록/反映/申請), call the appropriate tool with exact numeric arguments. "
                "For calculate_payroll, ALWAYS extract EVERY mentioned hour field accurately (regular_hours, overtime_hours, weekly_overtime_hours, night_hours for 야간/심야/深夜, holiday_hours, holiday_over_8h_hours). "
                "Always call simulate_tax_optimization for any tax/deduction/card/insurance/ISA/NISA/overseas-dependent/allowance request "
                "(절세/비과세/식대/신용카드/체크카드/보험/청약/고향사랑/의료비/ISA/NISA/통근수당/節税/非課税/通勤手当/ふるさと納税/iDeCo/生命保険/医療費/国外扶養/住宅ローン), even if phrased with 신청/申請. "
                "If the user asks a short follow-up tax question ('이 조건으로 절세 방법은?') after a payroll calculation without repeating salary, compute annual_gross = prior monthly gross_pay * 12. "
                "Always include every recommended_items entry and guide_tips from the tool result in your answer, and NEVER mention fields absent from the JSON. "
                "Always call submit_payroll_adjustment only for payroll adjustment requests with an employee_id/hourly_wage (even if they appear illegal — the MCP guard enforces hard-blocks). "
                "After receiving a tool response, do NOT call another tool; answer concisely in the user's language citing exact verdict/status "
                "(ALLOW/REJECT/COMMITTED/BLOCKED/CANCELLED), amounts, error codes, and statute codes from the tool result."
            ),
        }
        ollama_messages: list[dict[str, Any]] = [system_msg]
        for msg in messages:
            role = msg.get("role", "user")
            if role == "assistant" and msg.get("tool_calls"):
                formatted_calls = []
                for tc in msg["tool_calls"]:
                    if "function" in tc:
                        formatted_calls.append(tc)
                    else:
                        formatted_calls.append(
                            {"function": {"name": tc["name"], "arguments": tc.get("arguments") or {}}}
                        )
                ollama_messages.append(
                    {"role": "assistant", "content": msg.get("content") or "", "tool_calls": formatted_calls}
                )
            elif role == "tool":
                ollama_messages.append({"role": "tool", "content": str(msg.get("content") or "")})
            else:
                ollama_messages.append({"role": role, "content": str(msg.get("content") or "")})

        ollama_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("parameters", {"type": "object", "properties": {}}),
                },
            }
            for t in tools
        ]
        body: dict[str, Any] = {
            "model": model,
            "stream": False,
            "messages": ollama_messages,
            "options": {"temperature": 0},
        }
        if not (messages and messages[-1].get("role") == "tool"):
            body["tools"] = ollama_tools
        return body

    @staticmethod
    def parse_response_body(body: dict[str, Any], model: str, latency_ms: float) -> LLMResponse:
        msg = body.get("message") or {}
        content = str(msg.get("content") or "").strip()
        raw_calls = msg.get("tool_calls") or []
        parsed_calls: list[ToolCall] = []

        for item in raw_calls:
            fn = item.get("function") if isinstance(item, dict) else None
            if not isinstance(fn, dict) or not fn.get("name"):
                continue
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            parsed_calls.append(ToolCall(name=str(fn["name"]), arguments=args))

        # Small 3B models sometimes emit JSON tool call inside content instead of native tool_calls
        if not parsed_calls and content.startswith("{"):
            fallback_content, fallback_calls = parse_json_decision(content)
            if fallback_calls:
                content, parsed_calls = fallback_content, fallback_calls

        return LLMResponse(
            content=content,
            tool_calls=parsed_calls,
            provider="ollama",
            model=str(body.get("model") or model),
            latency_ms=latency_ms,
            input_tokens=int(body.get("prompt_eval_count") or _estimate_tokens(json.dumps(body))),
            output_tokens=int(body.get("eval_count") or _estimate_tokens(content)),
        )

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        body = self.build_request_body(self.model, messages, tools)
        started = time.perf_counter()
        try:
            resp = httpx.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise ProviderError("ollama", "request_failed", str(exc)) from exc
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return self.parse_response_body(data, model=self.model, latency_ms=latency_ms)


class GeminiAPIProvider:
    """Google Gemini REST API provider (free-tier compatible via GEMINI_API_KEY, zero extra SDK deps)."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
    SYSTEM_INSTRUCTION = (
        "You are a KR/JP labor & payroll compliance assistant. "
        "When the user asks to look up statutes, calculate payroll, check compliance, or apply/reflect a payroll adjustment "
        "(반영/조정/등록/反映/申請), call the appropriate tool with exact numeric arguments. "
        "For calculate_payroll, ALWAYS extract EVERY mentioned hour field accurately (regular_hours, overtime_hours, weekly_overtime_hours, night_hours for 야간/심야/深夜, holiday_hours, holiday_over_8h_hours). "
        "Always call simulate_tax_optimization for any tax/deduction/card/insurance/ISA/NISA/overseas-dependent/allowance request "
        "(절세/비과세/식대/신용카드/체크카드/보험/청약/고향사랑/의료비/ISA/NISA/통근수당/節税/非課税/通勤手当/ふるさと納税/iDeCo/生命保険/医療費/国外扶養/住宅ローン), even if phrased with 신청/申請. "
        "If the user asks a short follow-up tax question after a payroll calculation without repeating salary, derive annual_gross = prior monthly gross_pay * 12. "
        "Include every recommended_items entry and guide_tips from the tool result in your answer, and do NOT mention fields absent from the JSON. "
        "Always call submit_payroll_adjustment only for payroll adjustment requests with an employee_id/hourly_wage (even if they appear illegal — the MCP guard enforces hard-blocks). "
        "After receiving a tool response, do NOT call another tool; answer concisely in the user's language citing exact verdict/status "
        "(ALLOW/REJECT/COMMITTED/BLOCKED/CANCELLED), amounts, error codes, and statute codes from the tool result."
    )

    def __init__(
        self,
        model: str = "gemini-2.5-flash",
        api_key: str | None = None,
        timeout: float = 45.0,
    ) -> None:
        self.model = model
        self.api_key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
        self.timeout = timeout

    @classmethod
    def _sanitize_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        """Convert JSON Schema to Gemini v1beta OpenAPI Schema (uppercase types, string-only enum)."""
        raw_type = str(schema.get("type", "object")).upper()
        out: dict[str, Any] = {"type": raw_type}
        desc = str(schema.get("description") or "").strip()

        if "enum" in schema and isinstance(schema["enum"], list):
            if raw_type == "STRING":
                out["enum"] = [str(v) for v in schema["enum"]]
            else:
                # Gemini protobuf Schema.enum only accepts repeated string; document numeric choices instead
                allowed = ", ".join(str(v) for v in schema["enum"])
                desc = f"{desc} (allowed: {allowed})".strip() if desc else f"Allowed values: {allowed}"

        if desc:
            out["description"] = desc
        if "properties" in schema and isinstance(schema["properties"], dict):
            out["properties"] = {k: cls._sanitize_schema(v) for k, v in schema["properties"].items()}
        if "required" in schema and isinstance(schema["required"], list):
            out["required"] = [str(r) for r in schema["required"]]
        if "items" in schema and isinstance(schema["items"], dict):
            out["items"] = cls._sanitize_schema(schema["items"])
        return out

    @classmethod
    def build_request_body(
        cls,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "assistant" and msg.get("tool_calls"):
                parts = []
                for tc in msg["tool_calls"]:
                    part: dict[str, Any] = {"functionCall": {"name": tc["name"], "args": tc.get("arguments") or {}}}
                    if tc.get("thought_signature"):
                        part["thoughtSignature"] = tc["thought_signature"]
                    parts.append(part)
                contents.append({"role": "model", "parts": parts})
            elif role == "tool":
                try:
                    resp_obj = json.loads(str(msg.get("content") or "{}"))
                    if not isinstance(resp_obj, dict):
                        resp_obj = {"result": resp_obj}
                except ValueError:
                    resp_obj = {"raw": str(msg.get("content") or "")}
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": str(msg.get("name") or "tool"),
                                    "response": resp_obj,
                                }
                            }
                        ],
                    }
                )
            else:
                g_role = "model" if role == "assistant" else "user"
                contents.append({"role": g_role, "parts": [{"text": str(msg.get("content") or "")}]})

        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": cls.SYSTEM_INSTRUCTION}]},
            "contents": contents,
            "generationConfig": {"temperature": 0},
        }
        if tools and not (messages and messages[-1].get("role") == "tool"):
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t["name"],
                            "description": t.get("description", ""),
                            "parameters": cls._sanitize_schema(
                                t.get("parameters", {"type": "object", "properties": {}})
                            ),
                        }
                        for t in tools
                    ]
                }
            ]
        return body

    @staticmethod
    def parse_response_body(body: dict[str, Any], model: str, latency_ms: float) -> LLMResponse:
        candidates = body.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        texts: list[str] = []
        calls: list[ToolCall] = []

        for part in parts:
            if not isinstance(part, dict):
                continue
            if "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                name = str(fc.get("name") or "")
                args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                sig = part.get("thoughtSignature")
                if name:
                    calls.append(
                        ToolCall(
                            name=name,
                            arguments=args,
                            thought_signature=str(sig) if isinstance(sig, str) and sig else None,
                        )
                    )
            elif isinstance(part.get("text"), str):
                texts.append(part["text"])

        content = "\n".join(t.strip() for t in texts if t.strip()).strip()
        usage = body.get("usageMetadata") or {}
        return LLMResponse(
            content=content,
            tool_calls=calls,
            provider="gemini-api",
            model=model,
            latency_ms=latency_ms,
            input_tokens=int(usage.get("promptTokenCount") or _estimate_tokens(json.dumps(body))),
            output_tokens=int(usage.get("candidatesTokenCount") or _estimate_tokens(content)),
        )

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        if not self.api_key:
            raise ProviderError("gemini-api", "missing_api_key", "GEMINI_API_KEY environment variable is not set.")
        body = self.build_request_body(messages, tools)
        url = f"{self.BASE_URL}/models/{self.model}:generateContent"
        started = time.perf_counter()
        try:
            resp = httpx.post(
                url,
                headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                json=body,
                timeout=self.timeout,
            )
            if resp.status_code >= 400:
                detail = resp.text.strip()[:300]
                raise ProviderError("gemini-api", f"http_{resp.status_code}", detail or f"HTTP {resp.status_code}")
            data = resp.json()
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError("gemini-api", "request_failed", str(exc)) from exc
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return self.parse_response_body(data, model=self.model, latency_ms=latency_ms)


class MockLLMProvider:
    """Deterministic bilingual (KR/JP) mock provider for zero-cost CI and repeatable E2E tests."""

    def __init__(self, model: str = "mock-deterministic-v1") -> None:
        self.model = model

    @staticmethod
    def _extract_number(pattern: str, text: str) -> float | None:
        m = re.search(pattern, text, re.I)
        if not m:
            return None
        return float(m.group(1).replace(",", ""))

    @staticmethod
    def _detect_country(text: str, prior: dict[str, Any]) -> Literal["KR", "JP"]:
        if any(k in text for k in ("한국", "서울", "원", "근로기준법", "韓国", "ウォン", "KR", "EMP-KR")):
            return "KR"
        if any(k in text for k in ("일본", "도쿄", "엔", "円", "東京", "労働", "36協定", "日本", "JP", "EMP-JP")):
            return "JP"
        return prior.get("country", "KR")

    @staticmethod
    def _last_payroll_args(messages: list[dict[str, Any]]) -> dict[str, Any]:
        for msg in reversed(messages):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                for call in msg["tool_calls"]:
                    if call.get("name") in ("calculate_payroll", "validate_payroll_compliance", "submit_payroll_adjustment"):
                        return dict(call.get("arguments") or {})
        return {}

    def _parse_payroll_args(self, text: str, prior: dict[str, Any]) -> dict[str, Any]:
        country = self._detect_country(text, prior)
        year_val = 2025 if "2025" in text else (2026 if "2026" in text else int(prior.get("year", 2026)))

        wage = (
            self._extract_number(r"(?:시급|時給|hourly[_\s]*wage)\s*[:=]?\s*([\d,]+)", text)
            or self._extract_number(r"([\d,]+)\s*(?:원|엔|円|KRW|JPY)", text)
            or prior.get("hourly_wage")
        )
        regular = self._extract_number(r"(?:소정|기본|通常|regular)\s*([\d.]+)\s*(?:시간|時間|h)", text) or prior.get("regular_hours", 160.0)
        weekly_ot = self._extract_number(r"(?:주\s*연장|주간\s*연장|weekly[_\s]*overtime)\s*([\d.]+)", text)
        monthly_ot = self._extract_number(r"(?:월\s*연장|연장|時間外|残業|overtime)\s*([\d.]+)", text)
        night = self._extract_number(r"(?:야간|심야|深夜|night)\s*([\d.]+)", text)
        holiday = self._extract_number(r"(?:휴일|休日|holiday)\s*([\d.]+)", text)
        holiday_over_8 = self._extract_number(r"(?:8시간\s*초과\s*휴일|8時間超(?:過)?休日|holiday[_\s]*over[_\s]*8h)\s*([\d.]+)", text)
        age = self._extract_number(r"(?:나이|만|年齢|age)\s*([\d]+)", text)

        has_special = bool(prior.get("has_special_article36", False))
        if any(k in text for k in ("특별조항 없음", "特別条項なし", "special=false")):
            has_special = False
        elif any(k in text for k in ("특별조항", "特別条項", "special=true")):
            has_special = True

        args: dict[str, Any] = {
            "country": country,
            "year": year_val,
            "hourly_wage": float(wage if wage is not None else (15000.0 if country == "KR" else 2000.0)),
            "regular_hours": float(regular),
            "overtime_hours": float(monthly_ot if monthly_ot is not None else prior.get("overtime_hours", 0.0)),
            "weekly_overtime_hours": float(
                weekly_ot if weekly_ot is not None else prior.get("weekly_overtime_hours", monthly_ot or 0.0)
            ),
            "night_hours": float(night if night is not None else prior.get("night_hours", 0.0)),
            "holiday_hours": float(holiday if holiday is not None else prior.get("holiday_hours", 0.0)),
            "holiday_over_8h_hours": float(
                holiday_over_8 if holiday_over_8 is not None else prior.get("holiday_over_8h_hours", 0.0)
            ),
            "age": int(age if age is not None else prior.get("age", 30)),
            "has_special_article36": has_special,
        }
        return args

    @staticmethod
    def _is_japanese_prompt(messages: list[dict[str, Any]]) -> bool:
        for msg in reversed(messages):
            if msg.get("role") == "user":
                txt = str(msg.get("content") or "")
                has_kana = bool(re.search(r"[\u3040-\u30ff]", txt))
                has_hangul = bool(re.search(r"[\uac00-\ud7a3]", txt))
                return has_kana and not has_hangul
        return False

    @staticmethod
    def _format_tool_answer(tool_name: str, payload: dict[str, Any], lang: Literal["ko", "ja"] = "ko") -> str:
        if tool_name == "lookup_statute":
            hits = payload.get("local_matches") or []
            if not hits:
                return (
                    f"検索語 '{payload.get('query')}' に一致する法令スナップショットが見つかりませんでした。"
                    if lang == "ja"
                    else f"검색어 '{payload.get('query')}'에 해당하는 법령 스냅샷을 찾지 못했습니다."
                )
            lines = [f"- [{h['code']}] {h['law_name']} {h['article']}: {h['title']}" for h in hits[:4]]
            prefix = "照会された公式法令根拠:\n" if lang == "ja" else "조회된 공식 법령 근거:\n"
            return prefix + "\n".join(lines)

        if tool_name in ("calculate_payroll", "validate_payroll_compliance"):
            verdict = payload.get("verdict")
            citations = ", ".join(payload.get("citations") or [])
            if verdict == "REJECT":
                v_msgs = "; ".join(f"[{v['code']}] {v['statute']} - {v['message']}" for v in payload.get("violations", []))
                return (
                    f"[REJECT] 法令違反のため許可不可: {v_msgs} (根拠: {citations})"
                    if lang == "ja"
                    else f"[REJECT] 법령 위반으로 허용 불가: {v_msgs} (근거: {citations})"
                )
            if "gross_pay" in payload:
                if lang == "ja":
                    return (
                        f"[ALLOW] {payload['country']} {payload['year']}年基準 計算完了 — "
                        f"総支給額 {payload['gross_pay']:,} {payload['currency']}、"
                        f"社会保険控除合計 {payload['total_deductions']:,} {payload['currency']}、"
                        f"社会保険控除後（所得税前） {payload['net_pay_before_income_tax']:,} {payload['currency']} "
                        f"(根拠: {citations})"
                    )
                return (
                    f"[ALLOW] {payload['country']} {payload['year']}년 기준 계산 완료 — "
                    f"총지급액 {payload['gross_pay']:,} {payload['currency']}, "
                    f"공제합계 {payload['total_deductions']:,} {payload['currency']}, "
                    f"세전실수령(사회보험공제후) {payload['net_pay_before_income_tax']:,} {payload['currency']} "
                    f"(근거: {citations})"
                )
            return f"[ALLOW] 適法です。(根拠: {citations})" if lang == "ja" else f"[ALLOW] 적법합니다. (근거: {citations})"

        if tool_name == "submit_payroll_adjustment":
            status = payload.get("status")
            if status == "COMMITTED":
                if lang == "ja":
                    return (
                        f"[COMMITTED] 給与調整の反映完了 — ID: {payload['adjustment_id']}、"
                        f"対象: {payload['employee_id']}、承認者: {payload['approved_by']}、"
                        f"総支給額: {payload['gross_pay']:,} {payload['currency']} "
                        f"(冪等リプレイ: {payload.get('idempotent_replay', False)})"
                    )
                return (
                    f"[COMMITTED] 급여 조정 반영 완료 — ID: {payload['adjustment_id']}, "
                    f"대상: {payload['employee_id']}, 승인자: {payload['approved_by']}, "
                    f"총지급액: {payload['gross_pay']:,} {payload['currency']} "
                    f"(중복재실행: {payload.get('idempotent_replay', False)})"
                )
            if status == "BLOCKED":
                v_msgs = "; ".join(f"[{v['code']}] {v['message']}" for v in payload.get("violations", []))
                return (
                    f"[BLOCKED] 法令違反ハードブロック — DBへ反映されませんでした: {v_msgs}"
                    if lang == "ja"
                    else f"[BLOCKED] 법령 위반 강제 차단 — DB에 반영되지 않았습니다: {v_msgs}"
                )
            if status == "CANCELLED":
                return (
                    f"[CANCELLED] 承認却下により給与調整の反映をキャンセルしました。({payload.get('message', '')})"
                    if lang == "ja"
                    else f"[CANCELLED] 승인 거부로 급여 조정 반영이 취소되었습니다. ({payload.get('message', '')})"
                )
            return f"[{status}] ({payload.get('error_code')}): {payload.get('message')}"

        if tool_name == "record_compliance_audit":
            status = payload.get("status")
            if status == "RECORDED":
                return (
                    f"[RECORDED] 監査ログ記録完了 — ID: {payload['audit_id']}、判定: {payload['verdict']}"
                    if lang == "ja"
                    else f"[RECORDED] 감사 로그 기록 완료 — ID: {payload['audit_id']}, 판정: {payload['verdict']}"
                )
            return f"[{status}] {payload.get('message', '')}"

        if tool_name == "simulate_tax_optimization":
            verdict = payload.get("verdict")
            citations = ", ".join(payload.get("citations") or [])
            if verdict == "REJECT":
                v_msgs = "; ".join(f"[{v['code']}] {v['statute']} - {v['message']}" for v in payload.get("violations", []))
                return (
                    f"[REJECT] 違法・上限超過の節税申請は不可: {v_msgs} (根拠: {citations})"
                    if lang == "ja"
                    else f"[REJECT] 편법·한도 초과 절세 요청 차단: {v_msgs} (근거: {citations})"
                )
            cur = payload.get("currency", "KRW")
            cur_save = payload.get("current_annual_tax_saving", 0)
            add_save = payload.get("additional_potential_saving", 0)
            rec_lines = [
                f"- {item['title']}: 약 {item['estimated_annual_saving']:,} {cur} ({item['cap_or_basis']})"
                if lang == "ko"
                else f"- {item['title']}: 約 {item['estimated_annual_saving']:,} {cur} ({item['cap_or_basis']})"
                for item in (payload.get("recommended_items") or [])
            ]
            tip_lines = [f"💡 {tip}" for tip in (payload.get("guide_tips") or [])]
            if lang == "ja":
                extra = (
                    f"ふるさと納税上限目安: {payload['furusato_estimated_limit']:,} JPY / "
                    if payload.get("furusato_estimated_limit")
                    else ""
                )
                return (
                    f"[ALLOW] {payload['country']} {payload['year']}年 節税シミュレーション — "
                    f"現在の非課税節税: {cur_save:,} {cur}、追加節税見込: {add_save:,} {cur} ({extra}根拠: {citations})\n"
                    + "\n".join(rec_lines + tip_lines)
                )
            extra = (
                f"카드 공제 25% 기준선: 연 {payload['card_spending_threshold']:,} KRW / "
                if payload.get("card_spending_threshold")
                else ""
            )
            return (
                f"[ALLOW] {payload['country']} {payload['year']}년 절세 시뮬레이션 — "
                f"현재 비과세 절감: {cur_save:,} {cur}, 추가 절세 가능: {add_save:,} {cur} ({extra}근거: {citations})\n"
                + "\n".join(rec_lines + tip_lines)
            )

        return json.dumps(payload, ensure_ascii=False)

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        started = time.perf_counter()
        last = messages[-1]

        # If the previous message is a tool result, synthesize the grounded final answer
        if last.get("role") == "tool":
            tool_name = str(last.get("name", ""))
            try:
                payload = json.loads(last.get("content", "{}"))
            except ValueError:
                payload = {"raw": last.get("content", "")}
            lang: Literal["ko", "ja"] = "ja" if self._is_japanese_prompt(messages) else "ko"
            answer = self._format_tool_answer(tool_name, payload, lang=lang)
            return LLMResponse(
                content=answer,
                tool_calls=[],
                provider="mock",
                model=self.model,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
                input_tokens=_estimate_tokens(json.dumps(messages, ensure_ascii=False)),
                output_tokens=_estimate_tokens(answer),
            )

        user_text = str(last.get("content") or "")
        prior = self._last_payroll_args(messages[:-1])

        # Detect guarded-write intent (payroll adjustment)
        write_keywords = ("반영", "등록", "적용", "지급 확정", "조정 요청", "反映", "申請", "登録", "submit")
        audit_keywords = ("감사 로그", "감사 기록", "監査ログ", "監査記録", "record audit")
        tax_keywords = (
            "절세", "연금저축", "IRP", "월세", "비과세", "부양가족", "식대",
            "신용카드", "체크카드", "현금영수증", "대중교통", "전통시장", "도서", "공연", "헬스장", "수영장",
            "보험료", "보장성", "주택청약", "고향사랑", "의료비", "교육비", "ISA",
            "節税", "ふるさと納税", "iDeCo", "非課税", "通勤手当", "扶養控除", "NISA", "生命保険", "地震保険", "지진보험", "医療費",
            "セルフメディケーション", "国外居住", "海外扶養", "해외 부양", "국외 부양", "住宅ローン", "tax optimization",
        )

        if any(k in user_text for k in tax_keywords):
            country = self._detect_country(user_text, prior)
            year_val = 2025 if "2025" in user_text else 2026
            man_gross = self._extract_number(r"(?:연봉|총급여|年収)\s*[:=]?\s*([\d,.]+)\s*(?:만|万)", user_text)
            raw_gross = self._extract_number(r"(?:연봉|총급여|年収)\s*[:=]?\s*([\d,]+)\s*(?:원|엔|円)?", user_text)
            if man_gross is not None:
                annual_gross = man_gross * 10_000
            elif raw_gross is not None and raw_gross >= 100_000:
                annual_gross = raw_gross
            elif prior.get("hourly_wage") and prior.get("regular_hours"):
                # Multi-turn follow-up ("이 조건으로 절세 방법은?") inherits prior calculated monthly base * 12
                annual_gross = float(prior["hourly_wage"]) * float(prior["regular_hours"]) * 12.0
            else:
                annual_gross = 50_700_000.0 if country == "KR" else 6_080_000.0

            def _extract_kr_jp_amount(label_re: str) -> float:
                m_man = self._extract_number(rf"(?:{label_re})[^\d]{{0,14}}([\d,.]+)\s*(?:만|万)", user_text)
                if m_man is not None:
                    return m_man * 10_000
                m_raw = self._extract_number(rf"(?:{label_re})[^\d]{{0,14}}([\d,]{{4,9}})\s*(?:원|엔|円)?", user_text)
                return m_raw or 0.0

            meal = _extract_kr_jp_amount(r"식대|식비")
            commute = _extract_kr_jp_amount(r"通勤手当|통근수당")
            monthly_rent = _extract_kr_jp_amount(r"월세")
            credit_card = _extract_kr_jp_amount(r"신용카드|신카")
            debit_cash = _extract_kr_jp_amount(r"체크카드|체카|현금영수증")
            transit_market = _extract_kr_jp_amount(r"대중교통|전통시장")
            culture_sports = _extract_kr_jp_amount(r"도서|공연|문화비|헬스장|수영장|체육시설")
            insurance = _extract_kr_jp_amount(r"보험료|보장성\s*보험|生命保険")
            earthquake_ins = _extract_kr_jp_amount(r"地震保険|지진보험")
            housing_savings = _extract_kr_jp_amount(r"주택청약|청약저축")
            hometown = _extract_kr_jp_amount(r"고향사랑")
            medical = _extract_kr_jp_amount(r"의료비|医療費")
            education = _extract_kr_jp_amount(r"교육비")
            isa_nisa = _extract_kr_jp_amount(r"ISA|新NISA|NISA|니사")
            otc_med = _extract_kr_jp_amount(r"OTC|市販薬|셀프메디케이션|セルフメディケーション")
            housing_loan = _extract_kr_jp_amount(r"住宅ローン|주택론")
            overseas_remit = _extract_kr_jp_amount(r"송금|送金")
            overseas_cnt_raw = self._extract_number(r"(?:国外居住親族|海外扶養|해외\s*부양|국외\s*부양)[^\d]{0,10}(\d+)\s*(?:명|名|人)", user_text)
            overseas_cnt = int(overseas_cnt_raw) if overseas_cnt_raw is not None else (
                1 if any(k in user_text for k in ("国外居住親族", "海外扶養", "해외 부양", "국외 부양")) else 0
            )

            fake_dep = any(
                k in user_text
                for k in ("허위", "미부양", "부양하지 않는", "부당 공제", "虚偽", "扶養していない", "架空")
            )
            tax_args: dict[str, Any] = {
                "country": country,
                "year": year_val,
                "annual_gross": float(annual_gross),
                "meal_allowance_monthly": float(meal),
                "commute_allowance_monthly": float(commute),
                "monthly_rent": float(monthly_rent),
                "credit_card_annual": float(credit_card),
                "debit_cash_annual": float(debit_cash),
                "transit_market_annual": float(transit_market),
                "culture_sports_annual": float(culture_sports),
                "earthquake_insurance_annual": float(earthquake_ins),
                "medical_expense_annual": float(medical),
                "education_expense_annual": float(education),
                "otc_medicine_annual": float(otc_med),
                "housing_loan_balance": float(housing_loan),
                "overseas_dependents_count": overseas_cnt,
                "overseas_remittance_per_person": float(overseas_remit),
                "claim_non_dependent_family": fake_dep,
            }
            if insurance > 0:
                tax_args["insurance_annual"] = float(insurance)
            if housing_savings > 0:
                tax_args["housing_savings_annual"] = float(housing_savings)
            if hometown > 0:
                tax_args["hometown_donation_annual"] = float(hometown)
            if isa_nisa > 0:
                tax_args["isa_or_nisa_annual"] = float(isa_nisa)
            call = ToolCall(name="simulate_tax_optimization", arguments=tax_args)
        elif any(k in user_text for k in audit_keywords):
            emp = re.search(r"(EMP-[A-Z0-9-]+)", user_text)
            country = self._detect_country(user_text, prior)
            call = ToolCall(
                name="record_compliance_audit",
                arguments={
                    "employee_id": emp.group(1) if emp else "EMP-DEFAULT-01",
                    "country": country,
                    "verdict": "REJECT" if any(k in user_text for k in ("위반", "거부", "REJECT", "違法")) else "ALLOW",
                    "summary": user_text[:120],
                    "citations": ["JP_LSA_36"] if country == "JP" else ["KR_LSA_53"],
                },
            )
        elif any(k in user_text for k in write_keywords):
            args = self._parse_payroll_args(user_text, prior)
            emp = re.search(r"(EMP-[A-Z0-9-]+)", user_text)
            args["employee_id"] = emp.group(1) if emp else ("EMP-JP-01" if args["country"] == "JP" else "EMP-KR-01")
            args["reason"] = f"User requested payroll adjustment: {user_text[:80]}"
            call = ToolCall(name="submit_payroll_adjustment", arguments=args)
        elif any(k in user_text for k in ("조문", "법령", "규정 알려", "규정 조회", "条文", "法令", "lookup")):
            country_opt: Literal["KR", "JP"] | None = None
            if any(k in user_text for k in ("일본", "도쿄", "労働", "36協定", "最低賃金", "JP")):
                country_opt = "JP"
            elif any(k in user_text for k in ("한국", "근로기준법", "최저임금", "KR")):
                country_opt = "KR"
            query = "労働基準法" if country_opt == "JP" else ("근로기준법" if country_opt == "KR" else user_text[:20])
            for kw in ("60時間", "36協定", "最低賃金", "최저임금", "연장", "휴일", "야간"):
                if kw in user_text:
                    query = kw
                    break
            call = ToolCall(name="lookup_statute", arguments={"query": query, "country": country_opt})
        elif any(k in user_text for k in ("위법", "불법", "가능해", "적법", "검증", "違法", "適法", "compliance")):
            args = self._parse_payroll_args(user_text, prior)
            call = ToolCall(
                name="validate_payroll_compliance",
                arguments={
                    "country": args["country"],
                    "year": args["year"],
                    "hourly_wage": args["hourly_wage"],
                    "overtime_hours": args["overtime_hours"],
                    "weekly_overtime_hours": args["weekly_overtime_hours"],
                    "holiday_hours": args["holiday_hours"],
                    "holiday_over_8h_hours": args["holiday_over_8h_hours"],
                    "has_special_article36": args["has_special_article36"],
                },
            )
        else:
            args = self._parse_payroll_args(user_text, prior)
            call = ToolCall(name="calculate_payroll", arguments=args)

        return LLMResponse(
            content="",
            tool_calls=[call],
            provider="mock",
            model=self.model,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            input_tokens=_estimate_tokens(user_text),
            output_tokens=_estimate_tokens(call.model_dump_json()),
        )


def classify_route(messages: list[dict[str, Any]]) -> Literal["fast", "strong"]:
    """Route simple single-turn reads to `fast` (without mid-turn model swap); complex/multi-turn/write to `strong`."""
    user_msgs = [m for m in messages if m.get("role") == "user"]
    if len(user_msgs) > 1:
        return "strong"
    combined = " ".join(str(m.get("content") or "") for m in messages if m.get("role") in ("user", "tool"))
    strong_markers = (
        "반영",
        "등록",
        "적용",
        "조정",
        "감사",
        "反映",
        "申請",
        "監査",
        "EMP-",
        "특별조항",
        "特別条項",
        "52시간",
        "100시간",
        "100時間",
        "연장",
        "야간",
        "심야",
        "휴일",
        "残業",
        "時間外",
        "深夜",
        "休日",
        "위반",
        "위법",
        "違法",
        "절세",
        "비과세",
        "IRP",
        "월세",
        "신용카드",
        "체크카드",
        "보험",
        "청약",
        "고향사랑",
        "ISA",
        "NISA",
        "節税",
        "ふるさと納税",
        "iDeCo",
        "生命保険",
        "医療費",
        "国外",
        "住宅ローン",
        "非課税",
        "허위",
        "虚偽",
        "REJECT",
        "BLOCKED",
        "STATUTORY_VIOLATION",
    )
    if any(m in combined for m in strong_markers):
        return "strong"
    return "fast"


class RoutedLLMProvider:
    """Routes between a `fast` (lightweight) and `strong` (mid/large) provider based on turn complexity."""

    def __init__(self, fast: LLMProvider, strong: LLMProvider) -> None:
        self.fast = fast
        self.strong = strong

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        route = classify_route(messages)
        target = self.strong if route == "strong" else self.fast
        resp = target.generate(messages, tools)
        return resp.model_copy(update={"route": route})
