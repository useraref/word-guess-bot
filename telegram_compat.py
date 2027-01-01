"""Small compatibility helpers for Telegram library versions used by deployments."""

from telegram import InlineKeyboardButton as _InlineKeyboardButton


def button(text, *, callback_data=None, url=None, style=None):
    kwargs = {"callback_data": callback_data, "url": url}
    kwargs = {key: value for key, value in kwargs.items() if value is not None}
    if style:
        try:
            return _InlineKeyboardButton(text, **kwargs, style=style)
        except TypeError:
            # PTB 21 accepts newer Bot API fields through api_kwargs.
            return _InlineKeyboardButton(text, **kwargs, api_kwargs={"style": style})
    return _InlineKeyboardButton(text, **kwargs)
