"""Local task.md artifacts. A checkbox changes only on an explicit model update."""
import hashlib
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from services.youros_paths import youros_home

Kind = Literal["chat", "agent"]
RULE = """For every multi-step job start with a numbered plain-English roadmap.
Use '# Task: <title>', optional '## <milestone>' headings and one line per deliverable
like '- [ ] 1. Check the layout (~2m)'. Number continuously from 1. Estimate 1-3m
each (5m only for indivisible waits). Split parallel changes, cleanup, unit tests,
browser tests, visual review, docs, preflight, commit and each deploy into separate
steps when applicable. Include only authorized work. Mark [/] before starting,
[x] immediately when verified. Leave blocked work unchecked. Include subprogress
on long steps. Begin progress messages with '**Plan: Step X of Y (Z% done, N left, ~Tm remaining).**'"""
CHAT_RULE = RULE + """
yourOS saves your roadmap as task.md automatically. Print it as Markdown outside
code fences. For updates repeat only changed checkbox lines with the same numbers,
e.g. '- [x] 1. Check the layout (~2m)'. Omit the title to resume. A title always starts a new plan.
If using TodoWrite instead, send the full list on every change including estimates.
Skip the checklist for single-step jobs and simple questions."""

MARK = {"pending": " ", "in_progress": "/", "completed": "x"}
STATUS = {v: k for k, v in MARK.items()}
ITEM = re.compile(r"^- \[([ xX/])\]\s+(\d+)[.)]\s+(.+)$")
# "**Plan: Step 5 of 7 (57% done, ...).**" also says where the work is up to.
# "Plan:" or the percentage is needed, so ordinary sentences change nothing.
STEP = re.compile(
    r"^\W*(?:Plan:\s*Step\s+(\d+)\s+of\s+(\d+)\b|Step\s+(\d+)\s+of\s+(\d+)\s*\(\d+%)", re.IGNORECASE
)
TIME = re.compile(r"\s*\(?~(1|2|3|5)m\)?\s*$")
TIME_SPLIT = re.compile(r"\s*\(~(1|2|3|5)m\)(.*)$")


def plan_path(kind: Kind, key: str) -> Path:
    if kind not in ("chat", "agent"):
        raise ValueError("Unknown task owner")
    return youros_home() / "plans" / kind / hashlib.sha256(key.encode()).hexdigest() / "task.md"


def agent_instruction(name: str) -> str:
    path = plan_path("agent", name)
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"{RULE}\nKeep the live checklist in {path}. After the title show steps done, left and minutes remaining."


def _item(subject, status, group=""):
    subject = " ".join(subject.split())[:600]
    split = TIME_SPLIT.search(subject)
    if split:
        return dict(
            subject=subject[: split.start()].strip(),
            status=status,
            group=group,
            minutes=int(split[1]),
        )
    estimate = TIME.search(subject)
    return dict(subject=TIME.sub("", subject), status=status, group=group,
                minutes=int(estimate[1]) if estimate else 2)


def read_plan(kind: Kind, key: str) -> dict:
    path = plan_path(kind, key)
    plan = {"title": "", "todos": []}
    try:
        if path.is_symlink() or path.stat().st_size > 512_000:
            return plan
        lines = path.read_text(encoding="utf8").splitlines()
    except (OSError, UnicodeError):
        return plan
    group = ""
    for line in lines:
        if line.startswith("# "):
            plan["title"] = line[2:].removeprefix("Task: ").strip()
        elif line.startswith("## "):
            group = line[3:].strip()
        elif match := ITEM.match(line):
            plan["todos"].append(_item(match[3], STATUS[match[1].lower()], group))
    return plan


def _write(key, title, todos):
    path = plan_path("chat", key)
    path.parent.mkdir(parents=True, exist_ok=True)
    left = [t for t in todos if t["status"] != "completed"]
    done = len(todos) - len(left)
    minutes = sum(t["minutes"] for t in left)
    lines = [f"# Task: {title}", "", f"Progress: {done} of {len(todos)} steps done "
             f"({round(done * 100 / len(todos))}%), {len(left)} left, ~{minutes}m remaining.", ""]
    group = ""
    for i, item in enumerate(todos, 1):
        if item["group"] != group:
            group = item["group"]
            lines.append(f"## {group}")
        lines.append(f"- [{MARK[item['status']]}] {i}. {item['subject']} (~{item['minutes']}m)")
    with NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
        f.write("\n".join(lines) + "\n")
    os.replace(f.name, path)


class TaskStream:
    def __init__(self, key):
        self.key = key
        self.buffer = self.group = self.title = ""
        self.fenced = False
        self._streams: dict[str, tuple[str, bool]] = {}
        self.todos = []
        self._resumed = False
        self._saw_mismatched_item = False

    def _stream_key(self, frame: dict) -> str:
        msg_id = frame.get("message_id")
        if isinstance(msg_id, str) and msg_id:
            return f"id:{msg_id}"
        model = frame.get("model")
        if isinstance(model, str) and model:
            return f"model:{model}"
        return ""

    def _consume_chunk(self, stream_key: str, chunk: str) -> bool:
        buf, fenced = self._streams.get(stream_key, ("", False))
        lines = (buf + chunk).split("\n")
        next_buf = lines.pop()[-2048:]
        changed = False
        for raw in lines:
            line = raw.strip()
            if line.startswith(("```", "~~~")):
                fenced = not fenced
            if fenced:
                continue
            if line.startswith("# Task: "):
                self.title = line[8:][:180]
                self.todos = []
                changed = False
                self.group = ""
                self._resumed = False
                self._saw_mismatched_item = False
            elif m := STEP.match(line):
                changed = self._reach_step(int(m[1] or m[3]), int(m[2] or m[4])) or changed
            elif self.title and line.startswith("## "):
                self.group = line[3:][:120]
            elif m := ITEM.match(line):
                index = int(m[2]) - 1
                candidate = _item(m[3], STATUS[m[1].lower()], "")
                if not self.title:
                    old = read_plan("chat", self.key)
                    if not old["todos"]:
                        continue
                    if 0 <= index < len(old["todos"]):
                        if old["todos"][index]["subject"] != candidate["subject"]:
                            self._saw_mismatched_item = True
                            continue
                    elif (
                        index == len(old["todos"])
                        and TIME_SPLIT.search(m[3])
                        and not self._saw_mismatched_item
                    ):
                        pass
                    else:
                        continue
                    self.title, self.todos = old["title"], old["todos"]
                    self._resumed = True
                elif self._resumed:
                    if 0 <= index < len(self.todos):
                        if self.todos[index]["subject"] != candidate["subject"]:
                            self._saw_mismatched_item = True
                            continue
                    elif (
                        index == len(self.todos)
                        and TIME_SPLIT.search(m[3])
                        and not self._saw_mismatched_item
                    ):
                        pass
                    else:
                        continue
                if not 0 <= index <= len(self.todos) or index >= 500:
                    continue
                group = self.todos[index]["group"] if index < len(self.todos) else self.group
                candidate["group"] = group
                self.todos[index:index+1] = [candidate]
                changed = True
        if stream_key not in self._streams and len(self._streams) >= 16:
            oldest = next(iter(self._streams))
            del self._streams[oldest]
        self._streams[stream_key] = (next_buf, fenced)
        if stream_key == "":
            self.buffer, self.fenced = next_buf, fenced
        return changed

    def _reach_step(self, step, total):
        """Reaching step N means the ones before it are done."""
        if not self.title:
            saved = read_plan("chat", self.key)
            if len(saved["todos"]) != total:
                return False
            self.title, self.todos = saved["title"], saved["todos"]
            self._resumed = True
        if len(self.todos) != total or not 1 <= step <= total:
            return False
        if all(t["status"] == "completed" for t in self.todos[step - 1:]):
            return False  # already past this one
        before = [t["status"] for t in self.todos]
        for i, item in enumerate(self.todos, 1):
            if i < step:
                item["status"] = "completed"
            elif i == step:
                item["status"] = "in_progress"
            elif item["status"] == "in_progress":
                item["status"] = "pending"
        return before != [t["status"] for t in self.todos]

    def consume(self, frame):
        kind = frame.get("type")
        changed = False
        if kind == "todo-list" and isinstance(frame.get("todos"), list):
            self.todos = [_item(t.get("subject") or t.get("content"), t["status"])
                          for t in frame["todos"] if isinstance(t, dict)
                          and t.get("status") in MARK and isinstance(t.get("subject") or t.get("content"), str)]
            self.title = self.title or "Work plan"
            changed = True
        elif kind in ("token", "text"):
            chunk = frame.get("data")
            if not isinstance(chunk, str):
                return
            changed = self._consume_chunk(self._stream_key(frame), chunk)
        elif kind in ("done", "error"):
            sk = self._stream_key(frame)
            if sk:
                changed = self._consume_chunk(sk, "\n")
            else:
                for k in list(self._streams.keys()):
                    changed = self._consume_chunk(k, "\n") or changed
        if changed and self.todos:
            _write(self.key, self.title, self.todos)
            return {"type": "todo-list", "title": self.title, "todos": self.todos, "tab_id": self.key}
