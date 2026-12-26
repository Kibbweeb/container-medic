"""Ask for approval on Telegram. It polls for answers, so no public server is needed.

Run `python -m medic.telegram` once to find your chat ID.
"""
import os
import sys
import time
import uuid

import requests
from dotenv import load_dotenv

from .containers import shorten

MAX_TEXT = 3900  # Telegram refuses messages over 4096 characters


class TelegramError(Exception):
    pass


class Telegram:
    def __init__(self, token, chat_id=0):
        self.url = f"https://api.telegram.org/bot{token}/"
        self.chat_id = int(chat_id)
        self.offset = 0

    def call(self, method, **values):
        try:
            answer = requests.post(self.url + method, json=values, timeout=30).json()
        except requests.RequestException as error:
            # The original error text contains the web address, and so the secret token.
            raise TelegramError(f"{method} failed: {type(error).__name__}") from None
        if not answer["ok"]:
            raise TelegramError(f"{method} failed: {answer['description']}")
        return answer["result"]

    def updates(self, kind):
        """New messages or button taps. Waits up to 10 seconds for one to arrive."""
        updates = self.call("getUpdates", offset=self.offset, timeout=10, allowed_updates=[kind])
        if updates:
            self.offset = updates[-1]["update_id"] + 1
        return [update[kind] for update in updates if kind in update]

    def try_call(self, method, **values):
        """For messages that are nice to have: a network problem must not stop a repair."""
        try:
            self.call(method, **values)
        except TelegramError as error:
            print(f"  {error}")

    def tell(self, text):
        print(text)
        self.try_call("sendMessage", chat_id=self.chat_id, text=shorten(text, MAX_TEXT))

    def ask(self, text, no_longer_needed):
        """True for approve, False for reject, None if the problem went away first."""
        print(f"{text}\n\nWaiting for your answer on Telegram...")
        text = shorten(text, MAX_TEXT)
        request = uuid.uuid4().hex[:8]
        buttons = [[{"text": label, "callback_data": f"{label}:{request}"} for label in ("Approve", "Reject")]]
        message = None
        while not no_longer_needed():
            try:
                if message is None:
                    message = self.call(
                        "sendMessage", chat_id=self.chat_id, text=text, reply_markup={"inline_keyboard": buttons}
                    )
                taps = self.updates("callback_query")
            except TelegramError as error:
                print(f"  {error}. Trying again.")
                time.sleep(5)
                continue
            for tap in taps:
                if tap["from"]["id"] != self.chat_id:
                    continue  # anyone can find a bot, only the owner may approve
                answer, _, asked = tap.get("data", "").partition(":")
                if asked != request:
                    self.try_call("answerCallbackQuery", callback_query_id=tap["id"], text="This request has expired.")
                    continue
                self.try_call("answerCallbackQuery", callback_query_id=tap["id"])
                self.close(message, text, "Approved." if answer == "Approve" else "Rejected.")
                return answer == "Approve"
        if message:
            self.close(message, text, "No longer needed.")
        return None

    def close(self, message, text, outcome):
        """Editing the message also removes its buttons."""
        self.try_call(
            "editMessageText", chat_id=self.chat_id, message_id=message["message_id"], text=f"{text}\n\n{outcome}"
        )


def find_chat_id():
    load_dotenv()
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        sys.exit("Put your bot token after TELEGRAM_BOT_TOKEN= in the .env file first.")
    bot = Telegram(os.environ["TELEGRAM_BOT_TOKEN"])
    print(f"Open https://t.me/{bot.call('getMe')['username']} and send it any message. Waiting for 2 minutes...")
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        for message in bot.updates("message"):
            if message["chat"]["type"] == "private":
                print(f"Message from {message['from']['first_name']}. If that is you, put this line in .env:")
                print(f"TELEGRAM_CHAT_ID={message['chat']['id']}")
                return
    sys.exit("No message arrived.")


if __name__ == "__main__":
    try:
        find_chat_id()
    except TelegramError as error:
        sys.exit(str(error))
