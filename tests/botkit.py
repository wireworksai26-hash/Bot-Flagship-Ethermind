from __future__ import annotations

import itertools
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    AnswerPreCheckoutQuery,
    SendInvoice,
    SendMessage,
    SendPhoto,
)
from aiogram.types import CallbackQuery, Chat, Message, MessageEntity, PreCheckoutQuery, SuccessfulPayment, Update, User

from tests.conftest import BOT_TOKEN

_ids = itertools.count(1)


def _bind(update: Update, bot: Bot) -> Update:
    data = update.model_dump(by_alias=True, exclude_none=True, mode="json")
    return Update.model_validate(data, context={"bot": bot})


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls: list = []

    async def close(self):
        pass

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if type(method).__name__ in ("SendMessage", "SendPhoto", "SendInvoice", "SendDocument", "EditMessageText"):
            chat_id = method.chat_id if isinstance(getattr(method, "chat_id", None), int) else 1
            return Message(message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=chat_id, type="private"), text="ok")
        return True

    def of(self, kind):
        return [c for c in self.calls if isinstance(c, kind)]

    def texts(self, to: int | None = None) -> list[str]:
        out = []
        for c in self.of(SendMessage):
            if to is None or c.chat_id == to:
                out.append(c.text)
        return out

    def captions(self) -> list[str]:
        return [c.caption or "" for c in self.of(SendPhoto)]

    def answers(self) -> list[AnswerCallbackQuery]:
        return self.of(AnswerCallbackQuery)

    def button_data(self, call) -> list[str]:
        markup = getattr(call, "reply_markup", None)
        if markup is None:
            return []
        return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


def make_bot(session: FakeSession) -> Bot:
    return Bot(token=BOT_TOKEN, session=session)


def _user(uid: int, name: str = "Budi") -> User:
    return User(id=uid, is_bot=False, first_name=name, username=name.lower(), language_code="id")


def msg_update(uid: int, text: str, bot: Bot, name: str = "Budi") -> Update:
    entities = None
    if text.startswith("/"):
        entities = [MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))]
    return _bind(Update(
        update_id=next(_ids),
        message=Message(
            message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"),
            from_user=_user(uid, name), text=text, entities=entities,
        ),
    ), bot)


def cb_update(uid: int, data: str, bot: Bot, name: str = "Budi") -> Update:
    return _bind(Update(
        update_id=next(_ids),
        callback_query=CallbackQuery(
            id=str(next(_ids)), from_user=_user(uid, name), chat_instance="ci", data=data,
            message=Message(message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"), text="menu"),
        ),
    ), bot)


def precheckout_update(uid: int, payload: str, amount: int, bot: Bot, currency: str = "XTR") -> Update:
    return _bind(Update(
        update_id=next(_ids),
        pre_checkout_query=PreCheckoutQuery(id=str(next(_ids)), from_user=_user(uid), currency=currency, total_amount=amount, invoice_payload=payload),
    ), bot)


def paid_update(uid: int, payload: str, amount: int, charge_id: str, bot: Bot, currency: str = "XTR") -> Update:
    return _bind(Update(
        update_id=next(_ids),
        message=Message(
            message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"), from_user=_user(uid),
            successful_payment=SuccessfulPayment(
                currency=currency, total_amount=amount, invoice_payload=payload,
                telegram_payment_charge_id=charge_id, provider_payment_charge_id="prov-" + charge_id,
            ),
        ),
    ), bot)


__all__ = [
    "FakeSession", "make_bot", "msg_update", "cb_update", "precheckout_update", "paid_update",
    "SendInvoice", "SendMessage", "SendPhoto", "AnswerPreCheckoutQuery", "AnswerCallbackQuery",
]
