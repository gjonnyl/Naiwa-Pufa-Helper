import codecs
import csv
import json
from dataclasses import replace
from unittest.mock import Mock

from config import Config
from core.api_client import Choice, Question, LocalAnswerBank, match_answer
from core.bing_search import SearchResult, parse_bing_html, score_answers, search
from core.exam_worker import ExamWorker, Mode, submission_due
from core.selectors import QuestionRecorder, normalize_loose, parse_question

QUESTION = Question("first", "1． 应当保存哪项材料？", "single", (
    Choice("A", "口头说明"), Choice("B", "书面记录"),
))


def test_local_sample_bank_supports_normalized_titles(tmp_path):
    bank = tmp_path / "sample_bank.json"
    assert LocalAnswerBank(bank).ask(QUESTION) == ()
    bank.write_text(json.dumps({"应当保存哪项材料": ["书面记录"]}), encoding="utf-8")
    assert LocalAnswerBank(bank).ask(QUESTION) == ("书面记录",)


def test_preferences_round_trip_and_backward_compatibility(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"delay": 2.5, "license_key": "existing", "test_mode": true}', encoding="utf-8")
    config = Config.load(path)
    assert config.license_key == "existing" and config.delay == 2.5
    assert (config.skip_delay, config.submit_minutes, config.auto_next, config.bing_fallback) == (
        3.0, 3, True, True,
    )
    config.skip_delay = 10.0
    config.save(path)
    assert Config.load(path) == config
    assert "test_mode" not in json.loads(path.read_text(encoding="utf-8"))


def test_normalize_and_match_reordered_text_before_letter():
    assert normalize_loose("【单选题】 第１２题： 应当保存哪项材料？") == "应当保存哪项材料"
    assert normalize_loose("Ｂ．书面，记录。") == "书面记录"
    assert normalize_loose("三、行政法规") == "行政法规"
    assert normalize_loose("3.14") == "314"
    match = match_answer(QUESTION, (Choice("A", "书面，记录"),))
    assert match.ids == ("B",) and match.exact
    fallback = match_answer(QUESTION, (Choice("A", "未知选项"),))
    assert fallback.ids == ("A",) and not fallback.exact
    assert match_answer(QUESTION, ("Ｂ．",)).ids == ("B",)
    assert match_answer(QUESTION, ("未知选项",)) is None


def test_multi_and_judgment_match_and_reject_duplicates():
    multi = replace(QUESTION, kind="multi")
    assert match_answer(multi, ("书面记录", "口头说明")).ids == ("B", "A")
    assert match_answer(multi, ("书面记录", "B")) is None
    judge = replace(QUESTION, kind="judge", choices=(Choice("对", "对"), Choice("错", "错")))
    assert match_answer(judge, ("错误",)).ids == ("错",)


def test_bing_html_extracts_focus_bold_top_ten_and_scores_affirmation():
    html = (
        '<div class="b_focusTextLarge">正确答案：<strong>书面记录</strong>。</div>'
        '<ul><li class="b_algo"><p>应当归档书面记录，不应仅保留口头说明。</p></li>'
        + "".join(f'<li class="b_algo"><p>结果 {i}</p></li>' for i in range(2, 13)) + '</ul>'
    )
    snippets = parse_bing_html(html)
    assert any(part.source == "focus" and "正确答案" in part.text for part in snippets)
    assert any(part.source == "bold" and part.text == "书面记录" for part in snippets)
    assert sum(part.source == "result" for part in snippets) == 10
    assert all("结果 11" not in part.text for part in snippets)
    ids, confidence = score_answers(QUESTION, snippets)
    assert ids == ("B",) and confidence >= 0.85


def test_bing_partial_or_conflicting_mentions_do_not_auto_select():
    snippets = parse_bing_html(
        '<li class="b_algo">应当保存完整书面记录。</li>'
        '<li class="b_algo">不得保存书面记录。</li>'
    )
    assert score_answers(QUESTION, snippets)[1] < 0.85
    partial = parse_bing_html('<li class="b_algo">材料：书面记录、附件、备忘。</li>')
    assert score_answers(QUESTION, partial)[1] < 0.85


def test_bing_search_uses_encoded_query_and_returns_source_link():
    from io import BytesIO

    opener = Mock(return_value=BytesIO(
        '<div class="b_focusTextLarge">正确答案：书面记录。</div>'.encode()
    ))
    result = search(QUESTION, opener=opener)
    request = opener.call_args.args[0]
    assert request.full_url == result.url
    assert result.url.startswith("https://cn.bing.com/search?q=")
    assert result.answer == ("B",)


def test_recording_deduplicates_reordered_choices_and_exports_utf8_bom(tmp_path):
    storage = tmp_path / "questions.json"
    recorder = QuestionRecorder(storage)
    assert recorder.record(replace(QUESTION, selected=("B",)))
    reordered = replace(QUESTION, text="应当保存哪项材料", choices=QUESTION.choices[::-1])
    assert not QuestionRecorder(storage).record(reordered)
    output = tmp_path / "questions.csv"
    assert recorder.export(output) == 1
    assert output.read_bytes().startswith(codecs.BOM_UTF8)
    with output.open(encoding="utf-8-sig", newline="") as stream:
        header, row = csv.reader(stream)
    assert header == ["题型", "题目", "选项", "参考答案"]
    assert row == ["单选题", QUESTION.text, "口头说明 | 书面记录", "书面记录"]


def test_recording_judgment_and_csv_quote_escaping(tmp_path):
    question = replace(QUESTION, text='他问："如何处理",请判断', kind="judge",
                       choices=(Choice("X", "正确"), Choice("Y", "错误")))
    recorder = QuestionRecorder(tmp_path / "questions.json")
    assert recorder.record(question)
    assert not recorder.record(replace(question, kind="single"))
    path = tmp_path / "recorded.csv"
    recorder.export(path)
    actual = path.read_bytes()
    assert actual.startswith(codecs.BOM_UTF8)
    assert '"他问：""如何处理"",请判断"' in actual.decode("utf-8-sig")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream))[1] == ["判断题", question.text, "对 | 错", "需人工校对"]
    assert recorder.for_sync()[0]["options"] == "对 | 错"


def test_miss_delays_skip_and_bing_honors_confidence():
    now = 500
    worker = ExamWorker(clock=lambda: now, skip_delay=3.0)
    worker.start()
    ask = worker.scanned(worker.tick(), QUESTION)
    fallback = worker.replied(ask, ())
    assert fallback.kind == "search"
    assert worker.searched(fallback, SearchResult("", (), ("B",), 0.8)).kind == "notice"
    now += 2.99
    assert worker.tick() is None
    now += 0.02
    advance = worker.tick()
    assert (advance.kind, advance.mark) == ("advance", "miss")


def test_support_applies_only_high_confidence_and_manual_lock_bypasses_api():
    worker = ExamWorker()
    worker.start(Mode.SUPPORT)
    lookup = worker.scanned(worker.tick(), QUESTION)
    assert lookup.kind == "search"
    assert worker.searched(lookup, SearchResult("", (), ("B",), 0.9)).kind == "apply"
    worker.reset_credentials()
    worker.start()
    assert worker.scanned(worker.tick(), replace(QUESTION, locked=True)).kind == "advance"


def test_page_snapshot_and_threshold_use_seconds_without_rounding_up():
    raw = json.dumps({
        "key": "1", "text": "题目", "kind": "single", "exam": "exam",
        "choices": [{"id": "A", "text": "一"}, {"id": "B", "text": "二"}],
        "selected": [], "locked": True, "allAnswered": True, "seconds": 181,
    })
    question = parse_question(raw)
    assert question.locked and question.all_answered
    assert not submission_due(question, 3)
    assert submission_due(replace(question, remaining_seconds=180), 3)
    worker = ExamWorker()
    worker.start()
    assert worker.scanned(worker.tick(), question).kind == "completed"
    assert worker.mode is Mode.IDLE
