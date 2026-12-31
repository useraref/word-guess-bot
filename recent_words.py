"""Bounded in-memory recent answers per chat."""
from collections import OrderedDict, deque
import logging
import sqlite3

logger = logging.getLogger(__name__)


class RecentWords:
    def __init__(self, per_chat=200, max_chats=1024):
        self.per_chat = per_chat
        self.max_chats = max_chats
        self.chats = OrderedDict()
        self.store = None
        self.family = ""

    def attach(self, store, family):
        self.store, self.family = store, family

    async def hydrate(self, chat_id):
        if self.store and chat_id not in self.chats:
            try:
                words = await self.store.load(self.family, chat_id, self.per_chat)
            except sqlite3.Error:
                logger.exception("Could not load recent answers")
                return
            self.chats[chat_id] = deque(words, maxlen=self.per_chat)
            if len(self.chats) > self.max_chats:
                self.chats.popitem(last=False)

    async def remember_saved(self, chat_id, word):
        self.remember(chat_id, word)
        if self.store:
            try:
                await self.store.save(self.family, chat_id, word, self.per_chat)
            except sqlite3.Error:
                logger.exception("Could not save recent answer")

    def get(self, chat_id):
        return set(self.chats.get(chat_id, ()))

    def remember(self, chat_id, word):
        history = self.chats.setdefault(chat_id, deque(maxlen=self.per_chat))
        history.append(word)
        self.chats.move_to_end(chat_id)
        if len(self.chats) > self.max_chats:
            self.chats.popitem(last=False)
