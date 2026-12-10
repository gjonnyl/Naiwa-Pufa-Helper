"""Non-blocking state transitions. The UI executes each returned action."""

import time
from dataclasses import dataclass
from enum import Enum

from core.api_client import ApiError, AuthorizationError, Question, RateLimitError


class Mode(Enum):
    IDLE = "idle"
    AUTO = "auto"
    SINGLE = "single"


@dataclass(frozen=True)
class Action:
    kind: str
    token: int
    question: Question | None = None
    answer: tuple[str, ...] = ()
    message: str = ""


class ExamWorker:
    def __init__(self, delay: float = 1.0, *, clock=time.monotonic):
        self.clock = clock
        self.delay = delay
        self.mode = Mode.IDLE
        self.pending: Action | None = None
        self.not_before = 0.0
        self.rate_limit_until = 0.0
        self.minimum_delay = 0.0
        self.token = 0
        self.last_advanced_key: str | None = None

    def _action(self, kind, question=None, answer=(), message=""):
        self.token += 1
        action = Action(kind, self.token, question, answer, message)
        if kind in ("scan", "ask", "apply", "advance"):
            self.pending = action
        return action

    def start(self, mode: Mode = Mode.AUTO):
        self.pause()
        self.mode = mode

    def pause(self):
        self.mode = Mode.IDLE
        self.last_advanced_key = None
        self.invalidate_page()

    def invalidate_page(self):
        self.pending = None

    def reset_credentials(self):
        self.pause()
        self.rate_limit_until = self.not_before = self.minimum_delay = 0.0

    def tick(self) -> Action | None:
        if (self.mode is Mode.IDLE or self.pending is not None
                or self.clock() < max(self.not_before, self.rate_limit_until)):
            return None
        return self._action("scan")

    def _take(self, action: Action) -> bool:
        if self.pending != action:
            return False
        self.pending = None
        return True

    def scanned(self, action: Action, question: Question | None) -> Action | None:
        if not self._take(action):
            return None
        if question is None:
            self.pause()
            return self._action("notice", message="未找到可识别的题目，请打开考试答题页。")
        if question.page_key == self.last_advanced_key:
            self.pause()
            return self._action("notice", message="网页未进入下一题，已暂停自动答题。")
        self.last_advanced_key = None
        self.not_before = self.clock() + max(self.delay, self.minimum_delay)
        if self.mode is Mode.AUTO and question.selected:
            return self._action("advance", question, question.selected)
        return self._action("ask", question)

    def replied(self, action: Action, result: tuple[str, ...] | Exception) -> Action | None:
        current = self._take(action)
        if isinstance(result, AuthorizationError):
            self.pause()
            return self._action("authorization", message=str(result))
        if isinstance(result, RateLimitError):
            self.minimum_delay = max(2.0, self.minimum_delay)
            wait = max(10.0, result.retry_after)
            self.rate_limit_until = self.clock() + wait
            return self._action("notice", message=f"服务限流，等待 {wait:.0f} 秒后以较低速率继续。")
        if not current:
            return None
        if isinstance(result, Exception):
            self.pause()
            message = str(result) if isinstance(result, ApiError) else "答题服务请求失败。"
            return self._action("notice", message=message)
        if self.mode is Mode.SINGLE:
            self.pause()
            return self._action("answer", action.question, result)
        return self._action("apply", action.question, result)

    def page_result(self, action: Action, result: str | None) -> Action | None:
        if not self._take(action):
            return None
        if action.kind == "apply" and result == "applied":
            return self._action("advance", action.question, action.answer)
        if action.kind == "advance" and result == "advanced":
            self.last_advanced_key = action.question.page_key
            return self._action("answered")
        self.pause()
        if result == "finished":
            return self._action("notice", message="已到最后一题，请在网页上检查并提交。")
        return self._action("notice", message="题目或选项发生变化，已暂停自动答题。")
