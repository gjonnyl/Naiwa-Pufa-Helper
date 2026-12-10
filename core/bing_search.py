"""Bing search result extraction and conservative answer scoring."""

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from core.api_client import Question, judgment, normalize_loose

AUTO_CONFIDENCE = 0.85
POSITIVE = re.compile(r"正确(?:答案|选项)|参考答案|答案(?:是|为|[:：])|应选|符合|属于|可以|应当")
NEGATIVE = re.compile(r"不正确|(?:错误|不正确)选项|错误(?:的是|答案)|不属于|不符合|不得|禁止|排除|不应")
VERDICT = re.compile(r"(?:判断(?:结果)?|正确答案|参考答案|答案)(?:\s*[:：是为]+\s*|\s+)(正确|错误|对|错|√|×)(?![的答案选项])")
CLAUSES = re.compile(r"[。！？；，,;\n]")
VOID_TAGS = set("area base br col embed hr img input link meta param source track wbr".split())


@dataclass(frozen=True)
class Snippet:
    text: str
    source: str


@dataclass(frozen=True)
class SearchResult:
    url: str
    snippets: tuple[Snippet, ...]
    answer: tuple[str, ...]
    confidence: float


@dataclass
class _Fragment:
    source: str
    parts: list[str]
    excerpt: list[str] | None = None


class _BingParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, tuple[_Fragment, ...]]] = []
        self.fragments: list[_Fragment] = []
        self.results = 0

    def handle_starttag(self, tag, attrs):
        classes = set((dict(attrs).get("class") or "").split())
        parents = self.stack[-1][1] if self.stack else ()
        fragments = parents
        source = ""
        if tag == "li" and "b_algo" in classes:
            self.results += 1
            fragments = ()
            if self.results <= 10:
                source = "result"
        elif tag == "p" and any(part.source == "result" for part in parents):
            source = "excerpt"
        elif classes & {"b_focusTextLarge", "b_focusTextMedium", "b_focusTextSmall", "b_focusText"}:
            source = "focus"
        elif "b_ans" in classes and not parents:
            source = "featured"
        elif tag in ("strong", "b") and parents:
            source = "bold"
        if source:
            part = _Fragment(source, [])
            if source == "excerpt":
                result = next(part for part in reversed(parents) if part.source == "result")
                if result.excerpt is None:
                    result.excerpt = part.parts
            else:
                self.fragments.append(part)
            fragments += (part,)
        if tag in ("br", "p", "div", "h2", "li"):
            for part in parents:
                part.parts.append(" ")
        if tag not in VOID_TAGS:
            self.stack.append((tag, fragments))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break
        if tag in ("p", "div", "h2", "li") and self.stack:
            for part in self.stack[-1][1]:
                part.parts.append(" ")

    def handle_data(self, data):
        if self.stack and not any(tag in ("style", "script") for tag, _ in self.stack):
            for part in self.stack[-1][1]:
                part.parts.append(data)


def parse_bing_html(html: str) -> tuple[Snippet, ...]:
    parser = _BingParser()
    parser.feed(html)
    parser.close()
    order = {"focus": 0, "bold": 1, "featured": 2, "result": 3}
    unique = {}
    for fragment in sorted(parser.fragments, key=lambda part: order[part.source]):
        text = re.sub(r"\s+", " ", "".join(fragment.excerpt or fragment.parts)).strip()[:700]
        if text:
            unique.setdefault(text, Snippet(text, fragment.source))
    limits = {"focus": 6, "bold": 16, "featured": 6, "result": 10}
    snippets = []
    for snippet in unique.values():
        if limits[snippet.source]:
            snippets.append(snippet)
            limits[snippet.source] -= 1
    return tuple(snippets)


def _grams(text: str, width: int) -> set[str]:
    return {text[index:index + width] for index in range(len(text) - width + 1)}


def _option_score(option: str, snippet: Snippet) -> float:
    original = option
    option = normalize_loose(option)
    if not option:
        return 0
    scores = []
    for clause in CLAUSES.split(snippet.text):
        text = normalize_loose(clause)
        exact = len(option) >= 2 and option in text
        grams = _grams(option, 3)
        similarity = len(grams & _grams(text, 3)) / len(grams) if grams else 0
        if not exact and similarity < 0.6:
            continue
        context = clause.replace(original, "", 1) if exact else clause
        if NEGATIVE.search(context):
            scores.append(-0.6 if exact else -0.25)
            continue
        score = (0.64 if exact else 0.46 * similarity) + (0.27 if POSITIVE.search(context) else 0)
        if snippet.source in ("focus", "featured"):
            score += 0.06
        if snippet.source == "focus" and option == normalize_loose(snippet.text):
            score = max(score, 0.88)
        scores.append(score)
    positive = max((score for score in scores if score > 0), default=0)
    negative = min((score for score in scores if score < 0), default=0)
    return positive + negative


def score_answers(question: Question, snippets: tuple[Snippet, ...]) -> tuple[tuple[str, ...], float]:
    if question.kind in ("judge", "judgment"):
        verdicts = [judgment(match.group(1)) for snippet in snippets if snippet.source != "bold"
                    for match in VERDICT.finditer(snippet.text)]
        if len(set(verdicts)) == 1:
            ids = tuple(choice.id for choice in question.choices if judgment(choice.text) == verdicts[0])
            return (ids, 0.9) if len(ids) == 1 else ((), 0.0)
        return (), 0.0

    scores = []
    for choice in question.choices:
        evidence = [_option_score(choice.text, snippet) for snippet in snippets if snippet.source != "bold"]
        strongest = max(evidence, default=0)
        # A conflicting snippet must lower confidence even when another is affirmative.
        opposing = min(evidence, default=0)
        scores.append((max(0, strongest + min(0, opposing)), choice.id))
    scores.sort(reverse=True)
    if not scores or scores[0][0] == 0:
        return (), 0.0
    if question.kind in ("multi", "multiple"):
        selected = [(score, id_) for score, id_ in scores if score >= AUTO_CONFIDENCE]
        unselected = [score for score, _ in scores if score < AUTO_CONFIDENCE]
        if len(selected) >= 2 and (not unselected or max(unselected) < 0.5):
            return tuple(id_ for _, id_ in selected), round(min(score for score, _ in selected), 2)
        return tuple(id_ for score, id_ in scores if score >= 0.5), round(min(scores[0][0], 0.75), 2)
    score, id_ = scores[0]
    margin = score - (scores[1][0] if len(scores) > 1 else 0)
    confidence = min(score, 0.75) if margin < 0.15 else score
    return (id_,), round(confidence, 2)


def search_url(question: Question) -> str:
    return "https://cn.bing.com/search?" + urlencode({"q": question.search_text or question.text})


def search(question: Question, *, opener=None, timeout: float = 10) -> SearchResult:
    url = search_url(question)
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html",
                                    "Accept-Language": "zh-CN,zh;q=0.9"})
    with (opener or urlopen)(request, timeout=timeout) as response:
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ValueError("必应响应过大。")
    snippets = parse_bing_html(body.decode("utf-8", errors="replace"))
    answer, confidence = score_answers(question, snippets)
    return SearchResult(url, snippets, answer, confidence)
