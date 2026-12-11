import asyncio
import json
import logging
import os
import re
from collections import defaultdict
from urllib.parse import urlparse

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.helpers import new_text_message
from a2a.types import AgentCard, AgentInterface, Role, SendMessageRequest
from slack_bolt.async_app import AsyncApp

KAGENT_URL = os.environ.get("KAGENT_URL", "http://127.0.0.1:8083").rstrip("/")
DEFAULT_AGENT = os.environ.get("DEFAULT_AGENT", "kagent/observability-triage")
CHANNEL_AGENTS = json.loads(os.environ.get("CHANNEL_AGENTS", "{}"))
ALERTS_CHANNEL = os.environ.get("ALERTS_CHANNEL", "")

INVESTIGATION_PROMPT = (
    "Investigate this incident posted in our alerts channel. Answer in English, short, with: "
    "likely cause, evidence (the queries you ran and Grafana links), suggested next action, "
    "and your confidence. Do not ask questions; answer with what you can find.\n\n"
)

INCIDENT = re.compile(r"^[\s*_]*New incident for", re.MULTILINE)
# "*Checked URL:* `GET https://host/path`", the URL possibly wrapped in Slack's <...|label>
CHECKED_URL = re.compile(r"Checked URL\W*(?:[A-Z]+\s+)?<?(https?://[^\s>|`]+)")
THOUGHT = "kagent.dev/a2a/thought"

# The factory adds the A2A-Version: 1.0 header to this client. Agent turns take minutes.
factory = ClientFactory(ClientConfig(httpx_client=httpx.AsyncClient(timeout=600), streaming=False))

# shortcut: Slack thread -> kagent session map lives in memory, so a restart starts a new
# session in old threads; persist it if threads must survive restarts.
sessions: dict[str, str] = {}
locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def message_text(event: dict) -> str:
    """Join every text of a message. Bot messages put it in text, blocks or attachments."""
    texts = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str) and key in ("text", "title", "pretext", "value", "url"):
                    texts.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk({key: event.get(key) for key in ("text", "blocks", "attachments")})
    return "\n".join(dict.fromkeys(text for text in texts if text))


def should_investigate(text: str) -> bool:
    """Better Stack incident rules: new incidents only, minus resolutions and staging 503s."""
    url = CHECKED_URL.search(text)
    host = (urlparse(url.group(1)).hostname or "") if url else ""
    staging_503 = "Status 503" in text and host.endswith(".staging.evertrust.io")
    return bool(INCIDENT.search(text)) and "Automatically resolved" not in text and not staging_503


async def ask_agent(agent: str, text: str, context_id: str | None) -> tuple[str, str]:
    """Send text to a kagent agent ("namespace/name"). Returns the answer and the session ID."""
    # Card built here, not fetched: the served card points at the in-cluster controller URL.
    card = AgentCard(
        supported_interfaces=[
            AgentInterface(url=f"{KAGENT_URL}/agents/{agent}", protocol_binding="JSONRPC", protocol_version="1.0")
        ]
    )
    message = new_text_message(text, context_id=context_id, role=Role.ROLE_USER)
    async for response in factory.create(card).send_message(SendMessageRequest(message=message)):
        task = response.task
        # kagent returns a timeline: one artifact per model turn (text, then tool calls), one per tool result.
        # The answer is the last turn with text; earlier texts only announce tool calls.
        # A task paused for input has no artifact; its question is in the status message.
        turns = [a.parts for a in task.artifacts if any(p.text for p in a.parts)]
        parts = (turns[-1] if turns else []) or task.status.message.parts or response.message.parts
        answer = "\n".join(p.text for p in parts if p.text and not (THOUGHT in p.metadata and p.metadata[THOUGHT]))
        return answer or "The agent returned no text.", task.context_id or response.message.context_id
    raise RuntimeError("no response from the agent")


async def reply(client, channel: str, thread_ts: str, text: str):
    """Send text to the channel's agent in the thread's session and post the answer in the thread."""
    key = f"{channel}:{thread_ts}"
    async with locks[key]:
        try:
            answer, sessions[key] = await ask_agent(CHANNEL_AGENTS.get(channel, DEFAULT_AGENT), text, sessions.get(key))
        except Exception:
            logging.exception("kagent call failed for %s", key)
            sessions.pop(key, None)  # a dead session (expired or deleted) would fail every later call
            answer = "Sorry, the call to the agent failed. The next message in this thread starts a new session."
    await client.chat_postMessage(channel=channel, thread_ts=thread_ts, markdown_text=answer[:12000])


async def on_mention(event, context, client):
    text = event["text"].replace(f"<@{context.bot_user_id}>", "").strip()
    await reply(client, event["channel"], event.get("thread_ts", event["ts"]), text)


async def on_message(event, client):
    # Top-level bot posts only: edits (message_changed) and thread replies never start an investigation.
    if (
        event.get("channel") != ALERTS_CHANNEL
        or "thread_ts" in event
        or not event.get("bot_id")
        or event.get("subtype") not in (None, "bot_message")
    ):
        return
    text = message_text(event)
    if should_investigate(text):
        await reply(client, event["channel"], event["ts"], INVESTIGATION_PROMPT + text)


def register_handlers(app: AsyncApp):
    app.event("app_mention")(on_mention)
    app.event("message")(on_message)
