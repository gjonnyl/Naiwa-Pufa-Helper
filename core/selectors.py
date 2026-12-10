"""Rendered exam DOM adapter and question recording."""

import csv
import json
from pathlib import Path

from config import write_json
from core.api_client import Choice, Question, account_hash, normalize_loose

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
    if (operation !== "watch" && !onExam()) {
        if (globalThis.naiwaState?.mascot) globalThis.naiwaState.mascot.hidden = true;
        return null;
    }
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
    const titleNode = () => document.querySelector(selectors.title);
    const requestSupport = text => {
        if (!onExam()) return;
        const number = currentNumber();
        const title = titleNode()?.innerText.trim();
        if (number && title) memory.support = {exam: examIdentity(), number, title, text};
    };
    if (!memory.selectionListener) {
        memory.selectionListener = true;
        document.addEventListener("pointerup", event => {
            if (!event.isTrusted || event.button !== 0 || !onExam()) return;
            const selection = document.getSelection();
            const title = titleNode();
            const text = clean(selection?.toString());
            if (title?.contains(selection?.anchorNode) && title.contains(selection?.focusNode)
                && text.length >= 2 && text.length <= 256) requestSupport(text);
        });
    }

    const createMascot = source => {
        const host = document.createElement("naiwa-support");
        host.style.position = "fixed";
        host.style.inset = "auto 12px 72px auto";
        host.style.zIndex = "2147483640";
        host.hidden = true;
        const shadow = host.attachShadow({mode: "closed"});
        const style = document.createElement("style");
        style.textContent = `
            button { width:64px; height:64px; position:relative; padding:4px; border:0;
                border-radius:50%; cursor:pointer; touch-action:none; user-select:none;
                background:#f2fff0; box-shadow:0 3px 12px #22352f55;
                transition:scale .18s; }
            button:hover { scale:1.12; cursor:grab; }
            button:active { cursor:grabbing; }
            img { width:100%; height:100%; object-fit:contain; border-radius:50%;
                pointer-events:none; animation:breathe 3.2s ease-in-out infinite; }
            @keyframes breathe { 50% { transform:scale(1.06); } }
            @media (prefers-reduced-motion: reduce) { img { animation:none; } }
        `;
        const button = document.createElement("button");
        button.type = "button";
        button.title = "呼叫必应支援";
        button.setAttribute("aria-label", button.title);
        const image = document.createElement("img");
        image.src = source;
        image.alt = "🐸";
        image.draggable = false;
        button.append(image);
        shadow.append(style, button);
        const position = () => {
            if (memory.mascotPosition) {
                const {side, top} = memory.mascotPosition;
                host.style.inset = `${Math.max(0, Math.min(top, innerHeight - 64))}px ${side === "right" ? "10px" : "auto"} auto ${side === "left" ? "10px" : "auto"}`;
            }
        };
        window.addEventListener("resize", position);
        position();

        let drag = null;
        let moved = false;
        button.addEventListener("pointerdown", event => {
            if (!event.isTrusted || event.button !== 0) return;
            const bounds = host.getBoundingClientRect();
            drag = {x:event.clientX, y:event.clientY, left:bounds.left, top:bounds.top};
            moved = false;
            button.setPointerCapture(event.pointerId);
        });
        button.addEventListener("pointermove", event => {
            if (!drag) return;
            const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
            if (Math.hypot(dx, dy) > 5) moved = true;
            if (moved) {
                const left = Math.max(0, Math.min(drag.left + dx, innerWidth - 64));
                const top = Math.max(0, Math.min(drag.top + dy, innerHeight - 64));
                host.style.inset = `${top}px auto auto ${left}px`;
            }
        });
        button.addEventListener("pointerup", () => {
            if (!drag) return;
            if (moved) {
                const bounds = host.getBoundingClientRect();
                memory.mascotPosition = {
                    side: bounds.left + bounds.width / 2 < innerWidth / 2 ? "left" : "right",
                    top: bounds.top,
                };
                position();
            }
            drag = null;
        });
        button.addEventListener("pointercancel", () => { drag = null; moved = false; });
        button.addEventListener("click", event => {
            if (!event.isTrusted || (moved && event.detail)) return;
            if (!matchMedia("(prefers-reduced-motion: reduce)").matches) button.animate(
                [{transform:"scale(1)"}, {transform:"scale(.76, 1.17)"}, {transform:"scale(1.15, .88)"},
                 {transform:"scale(1)"}], {duration:380, easing:"ease-out"});
            requestSupport("");
        });
        button.addEventListener("contextmenu", event => {
            if (!event.isTrusted) return;
            event.preventDefault();
            event.stopPropagation();
            memory.hiddenMascot = memory.mascotQuestion;
            host.hidden = true;
        });
        document.body.append(host);
        return host;
    };
    if (settings.mascot && !memory.mascot?.isConnected) memory.mascot = createMascot(settings.mascot);
    if (operation === "watch") return null;
    if (operation === "restore-mascot") {
        memory.hiddenMascot = "";
        if (memory.mascot) memory.mascot.hidden = false;
        return null;
    }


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
    const text = item.querySelector(selectors.title)?.innerText.trim() || "";
    const type = clean(item.querySelector(selectors.type)?.innerText);
    const kind = item.querySelector(".judge-buttons") || type.includes("判断") ? "judge"
        : item.querySelector("input[type=checkbox]") || type.includes("多选") ? "multi"
        : item.querySelector("input[type=radio]") || type.includes("单选") ? "single" : "";
    const number = currentNumber();
    const options = all(selectors.option, item).map((element, index) => {
        const label = (element.querySelector(selectors.label)?.innerText || element.innerText).trim();
        const input = element.querySelector(selectors.input);
        const match = /^([A-HＡ-Ｈ])[.．、:：)）]\s*(.+)$/is.exec(label);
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
    const account = (() => {
        const header = document.querySelector(".header-view, header");
        if (!header) return "";
        const explicit = header.querySelector("[data-account-id], [data-user-id]");
        const present = clean(explicit?.dataset.accountId || explicit?.dataset.userId);
        if (present) return present.slice(0, 160);
        if (!clean(header.innerText).includes("退出登录")) return "";
        // The portal renders the header from USER_INFO. Only read its stable account identifier.
        const entry = document.cookie.split(";").map(value => value.trim())
            .find(value => value.startsWith("USER_INFO="));
        if (!entry) return "";
        try {
            const profile = JSON.parse(decodeURIComponent(entry.slice("USER_INFO=".length)));
            const id = profile.userId ?? profile.userName ?? profile.username;
            return typeof id === "string" || Number.isSafeInteger(id) ? clean(String(id)).slice(0, 160) : "";
        } catch (error) {
            return "";
        }
    })();
    const key = JSON.stringify([exam, number, text, kind, choices, account]);
    if (memory.mascotQuestion !== key) memory.hiddenMascot = "";
    memory.mascotQuestion = key;
    if (memory.mascot) memory.mascot.hidden = memory.hiddenMascot === key;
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
        let support = null;
        if (operation === "monitor" && memory.support) {
            const request = memory.support;
            memory.support = null;
            if (request.exam === exam && request.number === number && request.title === text) support = request.text;
        }
        return JSON.stringify({key, text, kind, choices, selected, locked, allAnswered, exam, seconds,
            account, support});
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
                    seconds if type(seconds) is int and seconds >= 0 else None,
                    account_hash(raw["account"]) if isinstance(raw.get("account"), str) else "")



def support_text(raw: str) -> str | None:
    try:
        value = json.loads(raw).get("support")
    except (ValueError, AttributeError, TypeError):
        return None
    return value if isinstance(value, str) else None


CSV_HEADER = ("题型", "题目", "选项", "参考答案")
KINDS = {"single": "单选题", "multi": "多选题", "judge": "判断题",
         "multiple": "多选题", "judgment": "判断题"}


class QuestionRecorder:
    def __init__(self, path: Path):
        self.path = path
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rows = {}
        self.rows = {}
        for row in rows.values() if isinstance(rows, dict) else ():
            if not isinstance(row, list) or not all(isinstance(cell, str) for cell in row):
                continue
            if len(row) == 11 and row[1] in KINDS:
                title, kind, *choices, answer = row
                options = "对 | 错" if KINDS[kind] == "判断题" else " | ".join(filter(None, choices))
                row = [KINDS[kind], title, options, answer.replace("；", " | ") or "需人工校对"]
            if len(row) == 4 and row[0] in KINDS.values() and normalize_loose(row[1]):
                self.rows.setdefault(normalize_loose(row[1]), row)

    def record(self, question: Question) -> bool:
        key = normalize_loose(question.text)
        if not key or key in self.rows:
            return False
        kind = KINDS[question.kind]
        options = "对 | 错" if kind == "判断题" else " | ".join(choice.text for choice in question.choices)
        answer = " | ".join(choice.text for choice in question.choices if choice.id in question.selected)
        row = [kind, question.text, options, answer or "需人工校对"]
        updated = {**self.rows, key: row}
        write_json(self.path, updated)
        self.rows = updated
        return True

    def export(self, destination: Path) -> int:
        with destination.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(CSV_HEADER)
            writer.writerows(self.rows.values())
        return len(self.rows)

    def for_sync(self) -> list[dict]:
        return [dict(zip(("type", "question", "options", "answer"), row)) for row in self.rows.values()]
