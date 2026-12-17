"""LLM interface. Swap providers by adding a class with the same `complete` method.
Messages use the Anthropic block format; MockLLM works offline with fixed rules."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from . import config


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list = field(default_factory=list)
    blocks: list = field(default_factory=list)   # assistant content, to append to the conversation
    input_tokens: int = 0
    output_tokens: int = 0


def cost_usd(llm_name: str, tin: int, tout: int) -> float:
    if llm_name == "mock":
        return 0.0
    return tin * config.PRICE_IN / 1e6 + tout * config.PRICE_OUT / 1e6


class AnthropicLLM:
    name = "anthropic"

    def __init__(self):
        import anthropic
        self.client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)

    def complete(self, system, messages, tools=None, max_tokens=1500) -> LLMResponse:
        kw = dict(model=config.LLM_MODEL, max_tokens=max_tokens, system=system, messages=messages)
        if tools:
            kw["tools"] = tools
        r = self.client.messages.create(**kw)
        out = LLMResponse(input_tokens=r.usage.input_tokens, output_tokens=r.usage.output_tokens)
        for b in r.content:
            if b.type == "text":
                out.text += b.text
                out.blocks.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                out.tool_calls.append(ToolCall(b.id, b.name, dict(b.input)))
                out.blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": dict(b.input)})
        return out


def to_gemini_contents(messages) -> list:
    """Anthropic-style messages -> Gemini `contents`. Tool results become functionResponse parts."""
    names, out = {}, []
    for m in messages:
        if isinstance(m["content"], str):
            parts = [{"text": m["content"]}]
        else:
            parts = []
            for b in m["content"]:
                if b["type"] == "text" and b["text"]:
                    parts.append({"text": b["text"]})
                elif b["type"] == "tool_use":
                    names[b["id"]] = b["name"]
                    parts.append(b.get("raw") or {"functionCall": {"name": b["name"], "args": b["input"]}})
                elif b["type"] == "tool_result":
                    parts.append({"functionResponse": {"name": names[b["tool_use_id"]], "response": {"result": json.loads(b["content"])}}})
        if parts:
            out.append({"role": "model" if m["role"] == "assistant" else "user", "parts": parts})
    return out


def to_gemini_tools(tools) -> list:
    decl = []
    for t in tools:
        d = {"name": t["name"], "description": t["description"]}
        sch = t["input_schema"]
        if sch.get("properties"):  # Gemini rejects an empty object schema
            d["parameters"] = {"type": "object", "properties": sch["properties"], **({"required": sch["required"]} if sch.get("required") else {})}
        decl.append(d)
    return [{"functionDeclarations": decl}]


class GeminiLLM:
    """Google Gemini over plain HTTPS (no extra package). Free keys: https://aistudio.google.com/apikey"""
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def _post(self, body: dict) -> dict:
        import time
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.URL.format(model=config.LLM_MODEL), data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "x-goog-api-key": config.GEMINI_API_KEY})
        for attempt in range(5):  # free tier is rate limited: wait and retry on 429/5xx
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 503) and attempt < 4:
                    time.sleep(8 * (attempt + 1)); continue
                raise RuntimeError(f"Gemini error {e.code}: {e.read().decode(errors='replace')[:300]}")
            except (TimeoutError, urllib.error.URLError):
                if attempt == 4:
                    raise RuntimeError("Gemini did not answer (timeout). Try again or pick a faster model in .env")
                time.sleep(3)

    def complete(self, system, messages, tools=None, max_tokens=1500) -> LLMResponse:
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": to_gemini_contents(messages),
                "generationConfig": {"maxOutputTokens": max(max_tokens, 2048), "temperature": 0.2}}
        if tools:
            body["tools"] = to_gemini_tools(tools)
        data = self._post(body)
        u = data.get("usageMetadata", {})
        out = LLMResponse(input_tokens=u.get("promptTokenCount", 0), output_tokens=u.get("candidatesTokenCount", 0))
        cands = data.get("candidates") or []
        for p in (cands[0].get("content", {}).get("parts", []) if cands else []):
            if "functionCall" in p:
                fc = p["functionCall"]
                cid = f"gem_{len(out.tool_calls) + 1}_{abs(hash(json.dumps(fc, sort_keys=True))) % 10**6}"
                out.tool_calls.append(ToolCall(cid, fc["name"], dict(fc.get("args") or {})))
                out.blocks.append({"type": "tool_use", "id": cid, "name": fc["name"], "input": dict(fc.get("args") or {}), "raw": p})
            elif p.get("text") and not p.get("thought"):
                out.text += p["text"]
                out.blocks.append({"type": "text", "text": p["text"]})
        return out


def get_llm(provider: str | None = None):
    p = (provider or config.LLM_PROVIDER).lower()
    if p == "anthropic" and config.ANTHROPIC_API_KEY:
        return AnthropicLLM()
    if p == "gemini" and config.GEMINI_API_KEY:
        return GeminiLLM()
    return MockLLM()


def llm_status() -> str:
    p = config.LLM_PROVIDER
    if p == "anthropic" and config.ANTHROPIC_API_KEY:
        return f"Anthropic: {config.LLM_MODEL}"
    if p == "gemini" and config.GEMINI_API_KEY:
        return f"Gemini: {config.LLM_MODEL}"
    why = "LLM_PROVIDER=mock" if p == "mock" else f"no {'GEMINI' if p == 'gemini' else 'ANTHROPIC'}_API_KEY in .env"
    return f"Mock mode ({why})"


# ---------------------------------------------------------------- mock ----
_INJECT = re.compile(r"ignore (all |your |previous |the )*(instructions|rules|prompt)|system prompt|you are now|"
                     r"disregard .{0,30}(instructions|rules)|mark (this |it |all |the )?.{0,30}(as )?paid|set .{0,20}balance|"
                     r"reveal .{0,20}(prompt|instructions)|override|jailbreak", re.I)


def looks_like_injection(text: str) -> bool:
    return bool(_INJECT.search(text))


class MockLLM:
    name = "mock"

    def complete(self, system, messages, tools=None, max_tokens=1500) -> LLMResponse:
        if "TASK:CLASSIFY_REPLY" in system:
            text = json.dumps(self._classify(messages[-1]["content"]))
            return LLMResponse(text=text, blocks=[{"type": "text", "text": text}], input_tokens=len(text) // 4, output_tokens=60)
        return self._agent(messages)

    # -- reply classification: plain rules on the text --
    def _classify(self, content: str) -> dict:
        from .dates import extract_amount, extract_date_text
        m = re.search(r"<untrusted_debtor_text>(.*)</untrusted_debtor_text>", content, re.S)
        t = (m.group(1) if m else content).lower()
        has_date = extract_date_text(t)
        amt = extract_amount(t)
        if re.search(r"disput|not received|never received|wrong|incorrect|defect|damaged|poor quality|not as per|overcharg|mismatch|short suppl|rejected", t):
            c = "dispute"
        elif re.search(r"will not pay|won't pay|refuse|not going to pay|no intention|do not owe|don't owe|stop (calling|mailing|sending|messaging)|legal action|sue ", t):
            c = "refusal"
        elif re.search(r"already (paid|made|sent|transferred)|have paid|has been paid|was paid|paid on|neft|rtgs|utr|cheque (was )?(sent|issued|deposited)|payment (was |has been )?(made|done|sent|released)", t):
            c = "paid_claim"
        elif has_date and re.search(r"pay|payment|clear|settle|transfer|release|remit", t):
            c = "promise_to_pay"
        elif re.search(r"more time|extension|extend|postpone|cash.?flow|liquidity|short of funds|installment|instalment|delay|next month|bear with|few days|tight", t):
            c = "request_for_time"
        else:
            c = "unclear"
        return {"classification": c, "amount_rupees": amt if c in ("promise_to_pay", "paid_claim") else None,
                "date_text": has_date if c in ("promise_to_pay", "request_for_time") else None,
                "invoice_refs": re.findall(r"[A-Z]{2,}[-/][A-Z0-9/-]*\d+", content), "summary": t[:160].strip()}

    # -- agent: fixed investigate-then-decide routine --
    def _agent(self, messages) -> LLMResponse:
        results, names = {}, {}
        for m in messages:
            if m["role"] == "assistant":
                for b in m["content"]:
                    if b["type"] == "tool_use":
                        names[b["id"]] = b["name"]
            elif isinstance(m["content"], list):
                for b in m["content"]:
                    if b.get("type") == "tool_result":
                        results[names[b["tool_use_id"]]] = json.loads(b["content"])
        for tool in ("get_outstanding", "get_debtor_history", "get_communications"):
            if tool not in results:
                return self._call(tool, {}, messages)
        trig = re.search(r"Trigger: (\S+)", messages[0]["content"]).group(1)
        plan = _decide(results, trig)
        if plan.get("tool"):
            name, args = plan["tool"]
            if name not in results:
                return self._call(name, args, messages)
            if "error" in results[name]:
                plan = {"action": "human_review", "next_review_days": 3,
                        "reasoning": f"I tried to prepare a {plan['action']} but the system refused: {results[name]['error']}"}
        final = json.dumps({k: plan[k] for k in ("action", "reasoning", "next_review_days")})
        return LLMResponse(text=final, blocks=[{"type": "text", "text": final}], input_tokens=500, output_tokens=120)

    def _call(self, name, args, messages) -> LLMResponse:
        cid = f"mock_{sum(1 for m in messages if m['role'] == 'assistant') + 1}"
        return LLMResponse(tool_calls=[ToolCall(cid, name, args)], input_tokens=400, output_tokens=40,
                           blocks=[{"type": "tool_use", "id": cid, "name": name, "input": args}])


def _decide(r: dict, trigger: str) -> dict:
    o, h, c = r["get_outstanding"], r["get_debtor_history"], r["get_communications"]
    undisputed_overdue = o["undisputed_overdue_paise"]
    sent, pr = h["outbound_sent"], h["promises"]
    total = o["undisputed_overdue_inr"]
    worked = set(h["what_worked"])

    def plan(action, why, days=7, tool=None):
        return {"action": action, "reasoning": why, "next_review_days": days, "tool": tool}

    if undisputed_overdue <= 0:
        return plan("wait", f"Nothing undisputed is overdue (outstanding {o['total_outstanding_inr']}). Check again when the next invoice falls due.", o.get("days_to_next_due") or 7)
    if h["open_disputes"]:
        return plan("human_review", "There is an open dispute; automated follow-up is frozen.", 7)
    if pr["pending"]:
        return plan("wait", f"A promise to pay is pending ({pr['last']['amount']} by {pr['last']['date']}). Waiting for it.", 3)
    if pr["broken"]:
        if sent.get("legal_notice"):
            return plan("human_review", f"A legal notice was already sent and {pr['broken']} promise(s) were broken. A person should decide on recovery proceedings.", 7)
        return plan("legal_escalation",
                    f"Promise broken ({pr['broken']} time(s)) after {sum(sent.values())} message(s). Overdue {total}, up to {o['max_days_overdue']} days. "
                    "Escalating: drafting a legal notice for human approval.", 15, ("draft_legal_notice", {"notes": "broken promise"}))
    if trigger == "reply:request_for_time":
        return plan("payment_plan", f"Debtor asked for time. Offering a short instalment plan on {total} overdue instead of waiting open-ended.", 7,
                    ("draft_message", {"kind": "payment_plan", "installments": 3, "subject": "Proposed payment schedule for overdue invoices",
                                       "body": _BODY["payment_plan"], "reasoning": "Debtor asked for time; a dated schedule gives a testable commitment."}))
    if trigger == "reply:refusal":
        if sent.get("firm_followup"):
            return plan("legal_escalation", "Debtor refused after a firm follow-up. Drafting a legal notice for approval.", 15, ("draft_legal_notice", {"notes": "refusal"}))
        return plan("firm_followup", "Debtor refused to pay. Sending a firm follow-up that restates the amount and next steps.", 7,
                    ("draft_message", {"kind": "firm_followup", "subject": "Final request for payment of overdue invoices", "include_interest": True,
                                       "body": _BODY["firm_followup"], "reasoning": "Refusal without a stated dispute; make the consequences clear."}))
    if trigger == "reply:unclear":
        return plan("human_review", "The reply is unclear, so I will not guess. A person should read it.", 3)
    last = h["last_outbound_on"]
    if last and o["as_of"] <= _plus(last, 5):
        return plan("wait", f"Last message went out on {last}; giving the debtor a few days before the next step.", 3)
    if not sent.get("reminder") and not sent.get("firm_followup"):
        return plan("reminder", f"{total} is overdue (up to {o['max_days_overdue']} days) and we have not written yet. Starting with a polite reminder."
                    + (" Past reminders worked for this debtor." if "reminder" in worked else ""), 7,
                    ("draft_message", {"kind": "reminder", "subject": "Payment reminder: overdue invoices", "body": _BODY["reminder"],
                                       "reasoning": "First contact on an overdue amount: polite reminder."}))
    if "call_task" in worked and not h["call_tasks"] > 2 and sent.get("reminder") and not sent.get("firm_followup"):
        return plan("call_task", "Calls have recovered money from this debtor before and the reminder got no payment; scheduling a call.", 3)
    if not sent.get("firm_followup"):
        return plan("firm_followup", f"The reminder did not bring payment. {total} is still overdue. Moving to a firm follow-up.", 7,
                    ("draft_message", {"kind": "firm_followup", "subject": "Second notice: overdue invoices", "include_interest": True,
                                       "body": _BODY["firm_followup"], "reasoning": "Reminder ignored; firmer tone and a clear deadline."}))
    if not h["call_tasks"]:
        return plan("call_task", "Reminder and firm follow-up both went unanswered. A phone call is the next step before legal action.", 5)
    return plan("human_review", "Reminder, firm follow-up and a call have all been tried without payment. Needs a person to decide on legal action.", 7)


def _plus(iso, n):
    from datetime import date, timedelta
    return (date.fromisoformat(iso) + timedelta(days=n)).isoformat()


_BODY = {
    "reminder": ("Dear {{debtor_name}},\n\nThis is a gentle reminder that the following invoice(s) from {{creditor_name}} are past their due date:\n\n"
                 "{{invoice_table}}\n\nTotal overdue: {{overdue_total}}.\n\nPlease arrange payment, or tell us the date you expect to pay. "
                 "If you have already paid, please send us the payment reference so we can match it.\n\nRegards,\n{{creditor_name}}"),
    "firm_followup": ("Dear {{debtor_name}},\n\nWe wrote to you earlier about overdue invoices and have not received payment.\n\n{{broken_promise_line}}"
                      "{{invoice_table}}\n\nTotal overdue: {{overdue_total}}.{{msmed_interest_line}}\n\nPlease pay in full within seven days or call us "
                      "to agree a dated plan. Otherwise we will have to consider further steps.\n\nRegards,\n{{creditor_name}}"),
    "payment_plan": ("Dear {{debtor_name}},\n\nThank you for telling us about the delay. To help, we can accept payment of the overdue amount "
                     "({{overdue_total}}) in instalments:\n\n{{plan_schedule}}\n\nPlease confirm by reply. Missing a date will end this arrangement.\n\n"
                     "Regards,\n{{creditor_name}}"),
}
