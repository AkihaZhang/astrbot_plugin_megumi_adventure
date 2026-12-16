"""一次业务操作共用一个结算时间和流水操作号。消息重投时不重复结算。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from .storage import Storage

MessageKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class Operation:
    at: datetime
    id: str


class Economy:
    def __init__(self, db: Storage, clock: Callable[[], datetime]):
        self.db = db
        self.clock = clock
        self.current: ContextVar[Operation | None] = ContextVar("operation", default=None)

    def now(self) -> datetime:
        op = self.current.get()
        return op.at if op else self.clock()

    @contextmanager
    def transaction(self, key: MessageKey | None) -> Iterator[bool]:
        with self.db.transaction():
            if self.current.get() is not None:
                yield True
                return
            at = self.clock()
            if key and not self.db.claim_message(key, int(at.timestamp())):
                yield False
                return
            token = self.current.set(Operation(at, uuid4().hex))
            try:
                yield True
            finally:
                self.current.reset(token)

    def change(self, gid: str, uid: str, delta: int, reason: str, actor: str = "") -> None:
        op = self.current.get()
        if not op:
            raise RuntimeError("结晶变动需要在业务事务内执行")
        self.db.post_crystals(gid, uid, delta, reason, op.at, op.id, actor)
