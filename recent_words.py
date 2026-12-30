"""Bounded in-memory recent answers per chat."""
from collections import OrderedDict, deque


class RecentWords:
    def __init__(self, per_chat=200, max_chats=1024):
        self.per_chat = per_chat
        self.max_chats = max_chats
        self.chats = OrderedDict()

    def get(self, chat_id):
        return set(self.chats.get(chat_id, ()))

    def remember(self, chat_id, word):
        history = self.chats.setdefault(chat_id, deque(maxlen=self.per_chat))
        history.append(word)
        self.chats.move_to_end(chat_id)
        if len(self.chats) > self.max_chats:
            self.chats.popitem(last=False)
