"""Non-blocking state transitions. The UI executes each returned action."""

import time
from dataclasses import dataclass
from enum import Enum

from core.api_client import ApiError, AuthorizationError, Choice, Question, RateLimitError, match_answer
from core.bing_search import AUTO_CONFIDENCE, SearchResult


class Mode(Enum):
    IDLE = "idle"
    AUTO = "auto"
    SINGLE = "single"
    SUPPORT = "support"


@dataclass(frozen=True)
class Action:
    kind: str
    token: int
    question: Question | None = None
    answer: tuple[str, ...] = ()
    message: str = ""
    mark: str = ""


class ExamWorker:
    def __init__(self, delay: float = 0.8, *, clock=time.monotonic, skip_delay: float = 3.0,
                 auto_next: bool = True, bing_fallback: bool = True):
        self.clock = clock
        self.delay = delay
        self.skip_delay = skip_delay
        self.auto_next = auto_next
        self.bing_fallback = bing_fallback
        self.mode = Mode.IDLE
        self.pending: Action | None = None
        self.deferred: tuple[float, Question] | None = None
        self.not_before = 0.0
        self.rate_limit_until = 0.0
        self.minimum_delay = 0.0
        self.token = 0
        self.last_advanced_key: str | None = None
        self.held_key: str | None = None

    def _action(self, kind, question=None, answer=(), message="", mark=""):
        self.token += 1
        action = Action(kind, self.token, question, answer, message, mark)
        if kind in ("scan", "ask", "search", "apply", "advance"):
            self.pending = action
        return action

    def start(self, mode: Mode = Mode.AUTO):
        self.pause()
        self.mode = mode

    def request_support(self, question: Question) -> Action:
        self.start(Mode.SUPPORT)
        return self._action("search", question)

    def pause(self):
        self.mode = Mode.IDLE
        self.last_advanced_key = self.held_key = None
        self.invalidate_page()

    def invalidate_page(self):
        self.pending = self.deferred = None

    def reset_credentials(self):
        self.pause()
        self.rate_limit_until = self.not_before = self.minimum_delay = 0.0

    def tick(self) -> Action | None:
        now = self.clock()
        if self.mode is Mode.IDLE or self.pending is not None:
            return None
        if self.deferred is not None:
            due, question = self.deferred
            if now < due:
                return None
            self.deferred = None
            return self._action("advance", question, mark="miss")
        if self.mode is not Mode.SUPPORT and now < max(self.not_before, self.rate_limit_until):
            return None
        return self._action("scan")

    def _take(self, action: Action) -> bool:
        if self.pending != action:
            return False
        self.pending = None
        return True

    def _finish(self):
        self.pause()
        return self._action("completed", message="答题卡已完成或已到最后一题，已停止自动答题。")

    def scanned(self, action: Action, question: Question | None) -> Action | None:
        if not self._take(action):
            return None
        if question is None:
            self.pause()
            return self._action("notice", message="未找到可识别的题目，请打开考试答题页。")
        if self.mode is Mode.AUTO and question.all_answered:
            return self._finish()
        if question.page_key == self.last_advanced_key:
            self.pause()
            return self._action("notice", message="网页未进入下一题，已暂停自动答题。")
        self.last_advanced_key = None
        if question.page_key == self.held_key:
            self.not_before = self.clock() + 0.4
            return None
        self.held_key = None
        self.not_before = self.clock() + max(self.delay, self.minimum_delay)
        if self.mode is Mode.SUPPORT:
            return self._action("search", question)
        if self.mode is Mode.AUTO and (question.selected or question.locked):
            return self._action("advance", question, question.selected)
        return self._action("ask", question)

    def replied(self, action: Action, result: tuple[str | Choice, ...] | Exception) -> Action | None:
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
        match = match_answer(action.question, result)
        if match:
            return self._answer(action.question, match.ids, "exact" if match.exact else "fuzzy")
        if self.bing_fallback:
            return self._action("search", action.question)
        return self._miss(action.question)

    def searched(self, action: Action, result: SearchResult | Exception) -> Action | None:
        if not self._take(action):
            return None
        if isinstance(result, SearchResult) and result.answer and result.confidence >= AUTO_CONFIDENCE:
            if self.mode is Mode.SUPPORT and (action.question.locked or action.question.selected):
                self.pause()
                return self._action("answer", action.question, result.answer, mark="bing")
            return self._answer(action.question, result.answer, "bing")
        return self._miss(action.question)

    def _answer(self, question: Question, ids: tuple[str, ...], mark: str) -> Action:
        if self.mode is Mode.SINGLE:
            self.pause()
            return self._action("answer", question, ids, mark=mark)
        return self._action("apply", question, ids, mark=mark)

    def _miss(self, question: Question) -> Action:
        if self.mode is Mode.AUTO:
            self.deferred = (self.clock() + self.skip_delay, question)
            return self._action("notice", message=f"当前题无可靠答案，等待 {self.skip_delay:g} 秒。")
        self.pause()
        return self._action("notice", message="当前题无可靠答案。")

    def page_result(self, action: Action, result: str | None) -> Action | None:
        if not self._take(action):
            return None
        if action.kind == "apply" and result == "applied":
            return self._action("advance", action.question, action.answer, mark=action.mark)
        if action.kind == "apply" and result == "manual" and self.mode is Mode.AUTO:
            return self._action("advance", action.question)
        if action.kind == "advance" and result == "advanced":
            self.last_advanced_key = action.question.page_key
            self.not_before = max(self.not_before, self.clock() + max(self.delay, self.minimum_delay))
            return self._action("answered", mark=action.mark)
        if action.kind == "advance" and result == "held":
            if self.mode is Mode.SUPPORT:
                self.pause()
            else:
                self.held_key = action.question.page_key
            return self._action("answered", mark=action.mark)
        if result == "finished":
            return self._finish()
        if result in ("changed", "manual") and self.mode is Mode.AUTO:
            return None
        self.pause()
        return self._action("notice", message="当前题目或选项发生变化，已暂停答题。")


def submission_due(question: Question, minutes: int) -> bool:
    return bool(question.exam_key and question.remaining_seconds is not None
                and 0 <= question.remaining_seconds <= minutes * 60)
