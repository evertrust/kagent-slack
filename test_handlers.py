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
            "artifacts": [
                {
                    "artifactId": "a1",
                    "parts": [{"text": "thinking...", "metadata": {"kagent.dev/a2a/thought": True}}, {"text": "42"}],
                }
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
