"""DOM adapter for the public site’s exam-detail view."""

import json

from core.api_client import Choice, Question

EXAM_ORIGIN = "https://gxpf.sft.gxzf.gov.cn"
EXAM_ROUTE = "/exam/wdks/details"

SELECTORS = {
    "question": ".question-content .question-item",
    "title": ".question-text:not(.text-right)",
    "type": ".question-type",
    "option": ".option-item, .judge-buttons button",
    "active_number": ".question-grid .question-number.current",
    "progress": ".question-nav .progress",
    "next": ".question-nav button",
}

# Every operation re-reads the rendered question before acting on it. Page
# variables and site endpoints are deliberately outside the adapter contract.
SCRIPT = r"""
(() => {
    const [operation, expected, wanted, selectors, origin, route] = ARGUMENTS;
    if (location.origin !== origin || location.pathname !== route) return null;
    const normalize = value => (value || "").replace(/\s+/g, " ").trim();
    const visible = element => element.getClientRects().length > 0
        && getComputedStyle(element).visibility === "visible";
    const items = [...document.querySelectorAll(selectors.question)].filter(visible);
    if (items.length !== 1) return null;
    const item = items[0];
    const text = normalize(item.querySelector(selectors.title)?.innerText);
    const type = normalize(item.querySelector(selectors.type)?.innerText);
    const kind = type.includes("多选") ? "multiple"
        : type.includes("判断") ? "judgment" : type.includes("单选") ? "single" : "";
    const activeNumber = document.querySelector(selectors.active_number)
        || document.querySelector(selectors.progress);
    const number = normalize(activeNumber?.innerText);
    const options = [...item.querySelectorAll(selectors.option)].filter(visible).map(element => {
        const label = normalize(element.innerText);
        const input = element.querySelector("input");
        const match = /^([^、]+)、\s*(.+)$/.exec(label);
        const id = kind === "judgment" ? label : (match?.[1] || "");
        return {
            id, text: match?.[2] || label, element,
            selected: Boolean(input?.checked || element.classList.contains("is-checked")
                || (kind === "judgment" &&
                    element.matches(".el-button--success, .el-button--danger"))),
            enabled: !input?.disabled && !element.matches(":disabled, .is-disabled"),
        };
    });
    const choices = options.map(({id, text}) => ({id, text}));
    const selected = options.filter(option => option.selected).map(option => option.id);
    if (!text || !kind || !number || choices.length < 2
        || choices.some(choice => !choice.id || !choice.text)
        || new Set(choices.map(choice => choice.id)).size !== choices.length) return null;
    const key = JSON.stringify([location.href, number, text, kind, choices]);
    if (operation === "scan") return JSON.stringify({key, text, kind, choices, selected});
    if (key !== expected) return "changed";
    if (operation === "apply") {
        const targets = wanted.map(id => options.find(option => option.id === id));
        if (selected.length || !targets.length || targets.some(option => !option?.enabled)) {
            return "unavailable";
        }
        for (const target of targets) target.element.click();
        return "applied";
    }
    if (operation === "advance") {
        if (selected.length !== wanted.length || !wanted.every(id => selected.includes(id))) {
            return "unconfirmed";
        }
        const next = [...document.querySelectorAll(selectors.next)]
            .filter(button => visible(button) && normalize(button.innerText) === "下一题");
        if (next.length !== 1) return "unavailable";
        if (next[0].matches(":disabled, .is-disabled")) return "finished";
        next[0].click();
        return "advanced";
    }
    return null;
})()
"""


def page_script(operation: str, question: Question | None = None,
                answer: tuple[str, ...] = ()) -> str:
    return SCRIPT.replace("ARGUMENTS", json.dumps([
        operation, question.page_key if question else "", answer,
        SELECTORS, EXAM_ORIGIN, EXAM_ROUTE,
    ]), 1)


def parse_question(raw) -> Question | None:
    if not isinstance(raw, str):
        return None
    try:
        raw = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    try:
        key, text, kind = (raw[field] for field in ("key", "text", "kind"))
        choices = tuple(Choice(item["id"], item["text"]) for item in raw["choices"])
        selected = tuple(raw["selected"])
    except (KeyError, TypeError):
        return None
    ids = {choice.id for choice in choices if isinstance(choice.id, str)}
    if (not isinstance(key, str) or not key or not isinstance(text, str) or not text
            or kind not in ("single", "multiple", "judgment") or len(choices) < 2
            or any(not isinstance(value, str) or not value
                   for choice in choices for value in (choice.id, choice.text))
            or len(ids) != len(choices)
            or any(not isinstance(value, str) or value not in ids for value in selected)):
        return None
    return Question(key, text, kind, choices, selected)
