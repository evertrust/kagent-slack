import asyncio
import json

import httpx
import pytest
from a2a.client import ClientConfig, ClientFactory

import handlers
from handlers import ask_agent, message_text, should_investigate

STAGING_503 = (
    "*Monitor:* demo-horizon\n*Cause:* Status 503\n"
    "*Checked URL:* `GET <https://demo.staging.evertrust.io/api/health>`"
)
PROD_503 = "*Monitor:* demo-horizon\n*Cause:* Status 503\n*Checked URL:* `GET <https://demo.example.com/api/health>`"


@pytest.mark.parametrize(
    "text, expected",
    [
        (f"*New incident for demo-horizon *\n{STAGING_503}", False),
        (f"*New incident for demo-horizon *\n{PROD_503}", True),
        # Only the checked URL's host counts: not a staging URL elsewhere, not a lookalike host.
        (f"*New incident for demo-horizon *\n{PROD_503}\n*Runbook:* https://wiki.staging.evertrust.io/503", True),
        ("*New incident for x *\n*Cause:* Status 503\n*Checked URL:* `GET https://a.staging.evertrust.io.example.com/`", True),
        ("*New incident for x *\n*Cause:* Status 503\n*Checked URL:* `GET https://a.b.staging.evertrust.io/api/v1`", False),
        ("*New incident for x *\nStatus 503\nChecked URL\nGET <https://a.staging.evertrust.io/|a.staging.evertrust.io>", False),
        ("*New incident for demo-horizon *\n*Cause:* Timeout\n*Checked URL:* https://demo.staging.evertrust.io", True),
        ("*New incident for Grafana: Container is repeatedly restarting *\n*Cause:* restarts", True),
        ("*Automatically resolved* New incident for demo-horizon", False),
        ("New incident for demo-horizon\nAutomatically resolved after 5 minutes", False),
        ("Jane Doe is now on-call for Platform", False),
        ("Is anyone looking at the New incident for demo-horizon?", False),
    ],
)
def test_should_investigate(text, expected):
    assert should_investigate(text) is expected


def test_message_text_reads_text_blocks_and_attachments():
    event = {
        "text": "",
        "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "*New incident for demo-horizon *"}}],
        "attachments": [
            {
                "fallback": "ignored",
                "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": STAGING_503}}],
                "fields": [{"title": "Team", "value": "sre"}],
            }
        ],
    }
    text = message_text(event)
    assert text.startswith("*New incident for demo-horizon")
    assert "Status 503" in text and "Team\nsre" in text and "ignored" not in text
    assert not should_investigate(text)
    assert message_text({"text": "New incident for x", "attachments": [{"text": "New incident for x"}]}) == "New incident for x"


def test_ask_agent_sends_a2a_1_0_and_reuses_the_session(monkeypatch):
    requests = []

    def kagent(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        task = {
            "id": "task-1",
            "contextId": "session-1",
            "status": {"state": "TASK_STATE_COMPLETED"},
            # kagent's timeline: a turn announcing a tool call, the tool result, then the final turn.
            "artifacts": [
                {
                    "artifactId": "a1",
                    "parts": [
                        {"text": "I'll look up the metric first."},
                        {"data": {"id": "c1", "name": "query", "args": {}}, "metadata": {"kagent.dev/a2a/part-type": "function_call"}},
                    ],
                },
                {
                    "artifactId": "a2",
                    "parts": [{"data": {"id": "c1", "name": "query", "response": {}}, "metadata": {"kagent.dev/a2a/part-type": "function_response"}}],
                },
                {
                    "artifactId": "a3",
                    "parts": [{"text": "thinking...", "metadata": {"kagent.dev/a2a/thought": True}}, {"text": "42"}],
                },
            ],
        }
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": json.loads(request.content)["id"], "result": {"task": task}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(kagent))
    monkeypatch.setattr(handlers, "factory", ClientFactory(ClientConfig(httpx_client=http, streaming=False)))

    assert asyncio.run(ask_agent("kagent/observability-triage", "hi", None)) == ("42", "session-1")
    asyncio.run(ask_agent("kagent/observability-triage", "again", "session-1"))

    first, second = requests
    assert str(first.url) == "http://127.0.0.1:8083/agents/kagent/observability-triage"
    assert first.headers["A2A-Version"] == "1.0"
    body = json.loads(first.content)
    assert body["method"] == "SendMessage"
    assert body["params"]["message"]["role"] == "ROLE_USER"
    assert "contextId" not in body["params"]["message"]
    assert json.loads(second.content)["params"]["message"]["contextId"] == "session-1"


def test_incident_and_mention_share_the_thread_session(monkeypatch):
    calls, posts = [], []

    async def fake_ask_agent(agent, text, context_id):
        calls.append((agent, text, context_id))
        return "answer", "session-1"

    class Client:
        async def chat_postMessage(self, **kwargs):
            posts.append(kwargs)

    class Context:
        bot_user_id = "UBOT"

    monkeypatch.setattr(handlers, "ask_agent", fake_ask_agent)
    monkeypatch.setattr(handlers, "ALERTS_CHANNEL", "CALERTS")
    monkeypatch.setattr(handlers, "CHANNEL_AGENTS", {"CALERTS": "kagent/platform-incidents"})
    incident = {"channel": "CALERTS", "ts": "1.0", "bot_id": "BX", "text": f"*New incident for demo-horizon *\n{PROD_503}"}

    async def run():
        for ignored in (
            {**incident, "thread_ts": "0.5"},
            {**incident, "subtype": "message_changed"},
            {**incident, "channel": "COTHER"},
            {k: v for k, v in incident.items() if k != "bot_id"},
        ):
            await handlers.on_message(ignored, Client())
        await handlers.on_message(incident, Client())
        await handlers.on_mention({"channel": "CALERTS", "ts": "2.0", "thread_ts": "1.0", "text": "<@UBOT> why?"}, Context(), Client())

    asyncio.run(run())
    # The trigger line is a contract with the platform-incidents prompt.
    trigger = f"Better Stack incident posted in the alerts channel:\n\n{incident['text']}"
    assert calls == [("kagent/platform-incidents", trigger, None), ("kagent/platform-incidents", "why?", "session-1")]
    assert [(p["channel"], p["thread_ts"], p["markdown_text"]) for p in posts] == [("CALERTS", "1.0", "answer")] * 2


def test_unmapped_channel_is_ignored(monkeypatch):
    calls, posts = [], []

    async def fake_ask_agent(agent, text, context_id):
        calls.append(agent)
        return "answer", "session-1"

    class Client:
        async def chat_postMessage(self, **kwargs):
            posts.append(kwargs)

    class Context:
        bot_user_id = "UBOT"

    monkeypatch.setattr(handlers, "ask_agent", fake_ask_agent)
    monkeypatch.setattr(handlers, "ALERTS_CHANNEL", "CALERTS")
    monkeypatch.setattr(handlers, "CHANNEL_AGENTS", {"CPUBLIC": "kagent/platform-assistant"})

    async def run():
        await handlers.on_mention({"channel": "COTHER", "ts": "1.0", "text": "<@UBOT> hi"}, Context(), Client())
        # The alerts channel itself is unmapped here: its incidents are ignored too.
        await handlers.on_message({"channel": "CALERTS", "ts": "2.0", "bot_id": "BX", "text": f"*New incident for demo-horizon *\n{PROD_503}"}, Client())

    asyncio.run(run())
    assert calls == [] and posts == []
