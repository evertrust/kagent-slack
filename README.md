# kagent-slack

Slack bot that talks to [kagent](https://kagent.dev) agents over A2A 1.0. Started from [kagent-dev/a2a-slack-template](https://github.com/kagent-dev/a2a-slack-template).

- **Mention**: mention the bot anywhere and it answers in the thread, with the agent mapped to the channel.
- **Incidents**: in the alerts channel, each top-level Better Stack message starting with `New incident for` is sent to the channel's agent, and its answer is posted in the incident's thread. The bot sends the line `Better Stack incident posted in the alerts channel:`, a blank line, then the incident text. The agent's system prompt holds the investigation instructions and the answer format, and keys on that exact line. Staging 503s (`Status 503` on a `.staging.evertrust.io` URL) and `Automatically resolved` messages are skipped.
- **Sessions**: one Slack thread is one kagent session, so a mention in a thread continues it. The thread to session map is kept in memory and lost on restart.

The bot uses Socket Mode, so it needs no inbound endpoint. Slack app: bot scopes `chat:write`, `app_mentions:read`, `channels:history`; events `app_mention` and `message.channels`; an app-level token with `connections:write`.

## Configuration

| Variable | Meaning |
|----------|---------|
| `SLACK_BOT_TOKEN` | Bot token (`xoxb-`) |
| `SLACK_APP_TOKEN` | App-level token (`xapp-`) for Socket Mode |
| `KAGENT_URL` | kagent controller A2A port, default `http://127.0.0.1:8083`. In cluster: `http://kagent-controller.kagent.svc:8083` |
| `DEFAULT_AGENT` | Agent for channels missing from `CHANNEL_AGENTS`, as `namespace/name`, default `kagent/platform-assistant` |
| `CHANNEL_AGENTS` | JSON map of Slack channel ID to `namespace/name`, default `{}` |
| `ALERTS_CHANNEL` | Slack channel ID where incidents are investigated; empty turns it off |

The bot calls `POST $KAGENT_URL/agents/<namespace>/<name>` (A2A JSON-RPC) with the `A2A-Version: 1.0` header.

## Run locally

```bash
kubectl port-forward -n kagent svc/kagent-controller 8083:8083
cp .env.example .env   # fill in the tokens and channel IDs
uv run --env-file .env main.py
```

Tests: `uv run pytest`.

## Image

`.github/workflows/build.yml` builds the `Dockerfile` and pushes `kagent-slack:<commit sha>` to Harbor on every push to `main`, or by hand from the Actions tab.
