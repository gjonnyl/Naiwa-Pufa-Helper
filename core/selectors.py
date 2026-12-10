"""Rendered exam DOM adapter and question recording."""

import csv
import json
from pathlib import Path

from config import write_json
from core.api_client import Choice, Question, normalize_loose

EXAM_ORIGIN = "https://gxpf.sft.gxzf.gov.cn"
EXAM_ROUTE = "/exam/wdks/details"

SELECTORS = {
    "question": ".question-content .question-item",
    "title": ".question-text:not(.text-right)",
    "type": ".question-type",
    "option": ".option-item, .judge-buttons button",
    "input": "input.el-radio__original, input.el-checkbox__original, input[type=radio], input[type=checkbox]",
    "label": ".el-radio__label div, .el-checkbox__label div",
    "sheet": ".dtk .question-number, .question-grid .question-number",
    "progress": ".question-nav .progress",
    "next": ".question-nav button",
    "timer": ".djs .el-countdown__number, .djs .el-statistic__number, .djs .timer, .djs",
    "submit": ".submit-area button",
    "dialog": ".el-message-box, [role=dialog]",
}

SCRIPT = r"""
(() => {
    const [operation, expected, wanted, selectors, origin, route, settings] = ARGUMENTS;
    if (location.origin !== origin) return null;
    const onExam = () => [route, "/portal" + route].includes(location.pathname);
    if (operation !== "watch" && !onExam()) return null;
    const examIdentity = () => JSON.stringify([location.href, performance.timeOrigin]);
    const exam = examIdentity();
    const clean = value => (value || "").replace(/\s+/g, " ").trim();
    const visible = node => node.getClientRects().length > 0
        && getComputedStyle(node).visibility === "visible";
    const all = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
    const disabled = node => node.matches(":disabled, .is-disabled, [aria-disabled=true]");
    const memory = globalThis.naiwaState ||= {exam, locks: new Set(), marks: new Map()};
    const resetForExam = current => {
        if (memory.exam !== current) {
            memory.exam = current;
            memory.locks.clear();
            memory.marks.clear();
        }
    };
    resetForExam(exam);
    const sheet = () => all(selectors.sheet);
    const currentNumber = () => {
        const current = sheet().find(node => node.classList.contains("current"));
        const progress = document.querySelector(selectors.progress);
        return clean(current?.innerText || progress?.innerText);
    };
    if (!memory.listening) {
        memory.listening = true;
        document.addEventListener("click", event => {
            const target = event.target instanceof Element ? event.target : null;
            if (!onExam() || memory.applying || !event.isTrusted
                || !target?.closest(selectors.option) || !target.closest(selectors.question)) return;
            resetForExam(examIdentity());
            const number = currentNumber();
            if (number) {
                memory.locks.add(number);
                memory.marks.delete(number);
                sheet().find(node => clean(node.innerText) === number)?.removeAttribute("data-naiwa");
            }
        }, true);
    }
    if (operation === "watch") return null;

    const seconds = all(selectors.timer).map(node => {
        const match = /(?:^|[^\d:])(\d{2}):([0-5]\d):([0-5]\d)(?![\d:])/.exec(clean(node.innerText));
        return match ? Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]) : null;
    }).find(value => value !== null) ?? null;
    const getDialogs = () => all(selectors.dialog);
    if (operation === "confirm") {
        if (settings.exam !== exam) return "changed";
        const boxes = getDialogs();
        const dialogs = boxes.filter(box => /(?:确定|确认|是否).{0,16}(?:交卷|提交试卷)/.test(clean(box.innerText)));
        const buttons = [...new Set(dialogs.flatMap(box => all("button", box)))]
            .filter(button => ["确定", "确认", "确认交卷", "提交试卷"].includes(clean(button.innerText)));
        if (!boxes.length) return "waiting";
        if (buttons.length !== 1 || disabled(buttons[0])) return "unavailable";
        buttons[0].click();
        return "confirmed";
    }

    const items = all(selectors.question);
    if (items.length !== 1) return null;
    const item = items[0];
    const text = clean(item.querySelector(selectors.title)?.innerText);
    const type = clean(item.querySelector(selectors.type)?.innerText);
    const kind = item.querySelector(".judge-buttons") || type.includes("判断") ? "judge"
        : item.querySelector("input[type=checkbox]") || type.includes("多选") ? "multi"
        : item.querySelector("input[type=radio]") || type.includes("单选") ? "single" : "";
    const number = currentNumber();
    const options = all(selectors.option, item).map((element, index) => {
        const label = clean(element.querySelector(selectors.label)?.innerText || element.innerText);
        const input = element.querySelector(selectors.input);
        const match = /^([A-HＡ-Ｈ])[.．、:：)）]\s*(.+)$/i.exec(label);
        const inputId = clean(input?.value).normalize("NFKC").toUpperCase();
        const id = kind === "judge" ? label : match?.[1].normalize("NFKC").toUpperCase()
            || (/^[A-H]$/.test(inputId) ? inputId : "ABCDEFGH"[index]);
        return {
            id, text: match?.[2] || label, element,
            selected: Boolean(input?.checked || element.classList.contains("is-checked")
                || (kind === "judge" &&
                    element.matches(".el-button--success, .el-button--danger, [aria-pressed=true]"))),
            enabled: !input?.disabled && !disabled(element),
        };
    });
    const choices = options.map(({id, text}) => ({id, text}));
    const selected = options.filter(option => option.selected).map(option => option.id);
    if (!text || !kind || !number || choices.length < 2
        || choices.some(choice => !choice.id || !choice.text)
        || new Set(choices.map(choice => choice.id)).size !== choices.length) return null;
    const key = JSON.stringify([exam, number, text, kind, choices]);
    const locked = memory.locks.has(number);
    const numbers = sheet();
    const allAnswered = !!numbers.length && numbers.every(node => node.classList.contains("answered"));
    const paint = () => {
        if (!document.getElementById("naiwa-answer-sheet")) {
            const style = document.createElement("style");
            style.id = "naiwa-answer-sheet";
            style.textContent = [
                ["exact", "#2a9957"], ["fuzzy", "#d87819"],
                ["bing", "#227bc2"], ["miss", "#c94e51"],
            ].map(([name, color]) => '.question-number[data-naiwa="' + name
                + '"] { outline: 2px solid ' + color + '; outline-offset: -2px; }').join("\n");
            (document.head || document.documentElement).append(style);
        }
        for (const node of numbers) {
            const mark = memory.marks.get(clean(node.innerText));
            if (mark) node.dataset.naiwa = mark;
            else node.removeAttribute("data-naiwa");
        }
    };
    if (operation === "scan" || operation === "monitor") {
        if (memory.marks.size) paint();
        return JSON.stringify({key, text, kind, choices, selected, locked, allAnswered, exam, seconds});
    }
    if (operation === "submit") {
        if (settings.exam !== exam || seconds === null || seconds > settings.threshold) return "changed";
        if (getDialogs().length) return "unavailable";
        const buttons = all(selectors.submit)
            .filter(button => ["交卷", "提交试卷", "提交答卷"].includes(clean(button.innerText)));
        if (buttons.length !== 1 || disabled(buttons[0])) return "unavailable";
        buttons[0].click();
        return "submitting";
    }
    if (key !== expected) return "changed";
    if (operation === "apply") {
        if (locked || selected.length) return "manual";
        const targets = wanted.map(id => options.find(option => option.id === id));
        if (!targets.length || targets.some(option => !option?.enabled)) return "unavailable";
        // Label activation can forward a trusted click to its associated input.
        memory.applying = true;
        try {
            for (const target of targets) target.element.click();
        } finally {
            memory.applying = false;
        }
        return "applied";
    }
    if (operation === "advance") {
        if (!locked && (selected.length !== wanted.length || !wanted.every(id => selected.includes(id)))) {
            return "unconfirmed";
        }
        if (!locked && settings.mark) {
            memory.marks.set(number, settings.mark);
            paint();
        }
        if (allAnswered) return "finished";
        const next = all(selectors.next).filter(button => clean(button.innerText) === "下一题");
        if (next.length === 1 && disabled(next[0])) return "finished";
        if (!settings.advance) return "held";
        if (next.length !== 1) return "unavailable";
        next[0].click();
        return "advanced";
    }
    return null;
})()
"""


def page_script(operation: str, question: Question | None = None,
                answer: tuple[str, ...] = (), **settings) -> str:
    return SCRIPT.replace("ARGUMENTS", json.dumps([
        operation, question.page_key if question else "", answer,
        SELECTORS, EXAM_ORIGIN, EXAM_ROUTE, settings,
    ]), 1)


def parse_question(raw) -> Question | None:
    if not isinstance(raw, str):
        return None
    try:
        raw = json.loads(raw)
        key, text, kind = (raw[field] for field in ("key", "text", "kind"))
        choices = tuple(Choice(item["id"], item["text"]) for item in raw["choices"])
        selected = tuple(raw["selected"])
    except (ValueError, KeyError, TypeError):
        return None
    if (not isinstance(key, str) or not key or not isinstance(text, str) or not text
            or kind not in ("single", "multi", "judge") or len(choices) < 2
            or any(not isinstance(value, str) or not value
                   for choice in choices for value in (choice.id, choice.text))):
        return None
    ids = {choice.id for choice in choices}
    if len(ids) != len(choices) or any(not isinstance(id_, str) or id_ not in ids for id_ in selected):
        return None
    seconds = raw.get("seconds")
    return Question(key, text, kind, choices, selected, raw.get("locked") is True,
                    raw.get("allAnswered") is True, raw.get("exam", ""),
                    seconds if type(seconds) is int and seconds >= 0 else None)


class QuestionRecorder:
    def __init__(self, path: Path):
        self.path = path
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rows = {}
        self.rows = rows if isinstance(rows, dict) else {}

    def record(self, question: Question) -> bool:
        options = [choice.text for choice in question.choices]
        key = json.dumps([question.kind, normalize_loose(question.text),
                          sorted(map(normalize_loose, options))], ensure_ascii=False)
        if key in self.rows:
            return False
        answer = [choice.text for choice in question.choices if choice.id in question.selected]
        row = [question.text, question.kind, *options[:8], *([""] * max(0, 8 - len(options))),
               "；".join(answer)]
        updated = {**self.rows, key: row}
        write_json(self.path, updated)
        self.rows = updated
        return True

    def export(self, destination: Path) -> int:
        with destination.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["题干", "题型", *[f"选项{letter}" for letter in "ABCDEFGH"], "答案"])
            for row in self.rows.values():
                if isinstance(row, list) and len(row) == 11 and all(isinstance(cell, str) for cell in row):
                    writer.writerow(["'" + cell if cell.lstrip().startswith(("=", "+", "-", "@"))
                                     else cell for cell in row])
        return len(self.rows)
