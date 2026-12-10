import asyncio
import logging
import os

from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from handlers import register_handlers

logging.basicConfig(level=logging.INFO)
app = AsyncApp(token=os.environ["SLACK_BOT_TOKEN"])
register_handlers(app)


async def main():
    logging.info("Starting kagent Slack bot")
    await AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start_async()


if __name__ == "__main__":
    asyncio.run(main())
