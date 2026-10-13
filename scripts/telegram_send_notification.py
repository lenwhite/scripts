# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "httpx>=0.28.1",
#     "python-telegram-bot[http2]>=22.8",
#     "typer>=0.27.3",
# ]
# ///

import asyncio
import sys
from enum import StrEnum
from typing import Annotated

import httpx
import typer
from telegram import Bot, LinkPreviewOptions
from telegram.error import InvalidToken, TelegramError, TimedOut
from telegram.request import HTTPXRequest


class ParseMode(StrEnum):
    MARKDOWN_V2 = "MarkdownV2"
    HTML = "HTML"
    NONE = "none"


async def send(
    token: str,
    chat_id: str,
    text: str,
    parse_mode: ParseMode,
    silent: bool,
    no_preview: bool,
) -> None:
    ipv4_only = httpx.AsyncHTTPTransport(http2=True, local_address="0.0.0.0")
    request = HTTPXRequest(httpx_kwargs={"transport": ipv4_only})
    async with Bot(token, request=request) as bot:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=None if parse_mode is ParseMode.NONE else parse_mode,
            disable_notification=silent,
            link_preview_options=(
                LinkPreviewOptions(is_disabled=True) if no_preview else None
            ),
        )


def main(
    token: Annotated[
        str,
        typer.Option(
            envvar="TELEGRAM_BOT_TOKEN", help="Bot API token from @BotFather."
        ),
    ],
    chat_id: Annotated[
        str,
        typer.Option(
            envvar="TELEGRAM_CHAT_ID", help="Recipient chat ID or @channelname."
        ),
    ],
    message: Annotated[
        str | None,
        typer.Argument(help="Text to send. Read from stdin when omitted."),
    ] = None,
    parse_mode: Annotated[
        ParseMode,
        typer.Option(case_sensitive=False, help="How Telegram should parse the text."),
    ] = ParseMode.MARKDOWN_V2,
    silent: Annotated[
        bool, typer.Option("--silent", help="Deliver without a notification sound.")
    ] = False,
    no_preview: Annotated[
        bool, typer.Option("--no-preview", help="Disable link previews.")
    ] = False,
) -> None:
    """Send a single Telegram message from a bot, then exit.

    For a private chat the chat ID is your own user ID. To find it, press Start
    on the bot, send it any message, then read `message.chat.id` from
    https://api.telegram.org/bot<token>/getUpdates
    """
    if message is None:
        if sys.stdin.isatty():
            raise typer.BadParameter("Provide MESSAGE or pipe text on stdin.")
        message = sys.stdin.read()
    if not message.strip():
        raise typer.BadParameter("Message is empty.")

    try:
        asyncio.run(send(token, chat_id, message, parse_mode, silent, no_preview))
    except InvalidToken:
        sys.exit("Error: the bot token was rejected by Telegram.")
    except TimedOut as error:
        sys.exit(f"Error: {error} ({type(error.__cause__).__name__})")
    except TelegramError as error:
        sys.exit(f"Error: {error}")


if __name__ == "__main__":
    typer.run(main)
