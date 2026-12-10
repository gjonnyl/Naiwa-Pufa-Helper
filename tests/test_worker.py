from dataclasses import replace

from core.api_client import AuthorizationError, Choice, Question, RateLimitError
from core.exam_worker import ExamWorker, Mode

QUESTION = Question("page/1", "Question", "single", (Choice("A", "One"), Choice("B", "Two")))


def test_rate_limit_halts_dispatch_then_resumes_at_reduced_rate():
    now = 100
    worker = ExamWorker(0.5, clock=lambda: now)
    worker.start()
    request = worker.scanned(worker.tick(), QUESTION)
    assert request.kind == "ask"
    assert worker.replied(request, RateLimitError()).kind == "notice"
    now = 109.99
    assert worker.tick() is None
    now = 110
    reply = worker.replied(worker.scanned(worker.tick(), QUESTION), ("A",))
    assert reply.kind == "apply"
    advance = worker.page_result(reply, "applied")
    assert advance.kind == "advance"
    assert worker.page_result(advance, "advanced").kind == "answered"
    now = 111.99
    assert worker.tick() is None
    now = 112
    request = worker.scanned(worker.tick(), replace(QUESTION, page_key="page/2"))
    assert request.kind == "ask"


def test_authorization_stops_and_requests_modal():
    worker = ExamWorker()
    worker.start()
    request = worker.scanned(worker.tick(), QUESTION)
    assert worker.replied(request, AuthorizationError("DEVICE_LIMIT")).kind == "authorization"
    assert worker.mode is Mode.IDLE
    assert worker.tick() is None


def test_single_query_displays_answer_without_applying():
    worker = ExamWorker()
    worker.start(Mode.SINGLE)
    request = worker.scanned(worker.tick(), QUESTION)
    assert worker.replied(request, ("A",)).kind == "answer"
    assert worker.mode is Mode.IDLE


def test_page_change_discards_pending_success():
    worker = ExamWorker()
    worker.start()
    request = worker.scanned(worker.tick(), QUESTION)
    worker.invalidate_page()
    assert worker.replied(request, ("A",)) is None


def test_unchanged_question_after_advancing_stops_the_worker():
    now = 100
    worker = ExamWorker(0.5, clock=lambda: now)
    worker.start()
    answered = replace(QUESTION, selected=("A",))
    advance = worker.scanned(worker.tick(), answered)
    assert advance.kind == "advance"
    worker.page_result(advance, "advanced")
    now = 101
    notice = worker.scanned(worker.tick(), answered)
    assert notice.kind == "notice"
    assert worker.mode is Mode.IDLE
