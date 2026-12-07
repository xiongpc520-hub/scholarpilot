"""ScholarPilot repair engine.

The model only proposes a structured change with supporting quotes. This module
decides whether the change is admissible, repairs the plan deterministically and
verifies the result. The incoming plan is never mutated: a proposal is returned
for the student to accept or reject.

Nothing is confirmable unless every gate passes: the quotes must be locatable in
the notification, the new deadline must be the one the notification actually
states as the new one, and the independent verifier must report no hard
constraint violation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Dict, List, Optional, Tuple

from algorithms.scheduler import Request, build_slots, merge_slots, schedule

STATUS_VERIFIED = "verified"
STATUS_GAP = "gap"
STATUS_CLARIFY = "clarify"
STATUS_REJECTED = "rejected"
STATUS_OK = "ok"

EVIDENCE_TASK = "task"
EVIDENCE_NEW_DEADLINE = "new_deadline"

_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_DAY_FIRST = re.compile(
    r"\b(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?P<month>[A-Za-z]{3,9})\.?\s+(?P<year>\d{4})\b"
)
_MONTH_FIRST = re.compile(
    r"\b(?P<month>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>\d{4})\b"
)
_ISO_DATE = re.compile(r"\b(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\b")
_TIME_AFTER = re.compile(
    r"\s*,?\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<meridiem>[AaPp]\.?[Mm]\.?)?"
)
_TIMEZONE_AFTER = re.compile(r"\s*(?P<zone>[A-Z]{2,5})\b")
_SENTENCE_END = re.compile(r"[.!?]")
_COURSE_CODE = re.compile(r"\b([A-Z]{2,4}\d{4})\b")

_NEW_CUES = (
    r"\bbrought forward\b",
    r"\bmoved (?:earlier )?to\b",
    r"\brescheduled to\b",
    r"\bpostponed to\b",
    r"\bextended to\b",
    r"\bnew (?:submission )?deadline\b",
    r"\bnow due\b",
    r"\bis now\b",
    r"\bwill now\b",
)
_OLD_CUES = (
    r"\bpreviously\b",
    r"\boriginally\b",
    r"\boriginal deadline\b",
    r"\bold deadline\b",
    r"\bformer deadline\b",
    r"\binstead of\b",
    r"\bwas due\b",
    r"\bwas\b",
    r"\bfrom\b",
)
_DEADLINE_WORDS = (
    r"\bdeadline\b",
    r"\bdue\b",
    r"\bsubmission\b",
    r"\bsubmit\b",
    r"\bcloses?\b",
    r"\bclosing\b",
    r"\bextension\b",
    r"\bpostpone\w*\b",
)


@dataclass(frozen=True)
class Task:
    task_id: str
    title: str
    deadline: datetime
    required_minutes: int


@dataclass(frozen=True)
class Block:
    task_id: str
    start: datetime
    end: datetime
    locked: bool = False
    completed: bool = False

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)


@dataclass(frozen=True)
class Plan:
    plan_start: datetime
    free_windows: Tuple[Tuple[datetime, datetime], ...]
    tasks: Dict[str, Task]
    blocks: Tuple[Block, ...]


@dataclass(frozen=True)
class Extraction:
    change_type: str
    task_id: Optional[str]
    candidate_task_ids: Tuple[str, ...]
    old_deadline: Optional[str]
    old_deadline_source: str
    new_deadline: Optional[str]
    relative_date: bool
    timezone: str
    evidence: Dict[str, str]


@dataclass(frozen=True)
class DateMention:
    value: date
    clock: Optional[time]
    start: int
    end: int
    zone: Optional[str] = None
    clock_invalid: bool = False


@dataclass
class RepairResult:
    case_id: str
    status: str
    confirmable: bool
    path: List[str]
    reasons: List[str]
    proposed_blocks: List[Block]
    moved: List[Dict[str, object]]
    unassigned: List[Dict[str, object]]
    gap_minutes: int
    verification: Dict[str, object]
    plan: Plan
    slack: List[Dict[str, object]] = field(default_factory=list)


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _fmt(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M")


def load_cases(path) -> List[dict]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)["cases"]


def build_plan(raw: dict) -> Plan:
    tasks = {
        item["task_id"]: Task(
            task_id=item["task_id"],
            title=item["title"],
            deadline=parse_dt(item["deadline"]),
            required_minutes=item["required_minutes"],
        )
        for item in raw["tasks"]
    }
    blocks = tuple(
        Block(
            task_id=item["task_id"],
            start=parse_dt(item["start"]),
            end=parse_dt(item["end"]),
            locked=item.get("locked", False),
            completed=item.get("completed", False),
        )
        for item in raw["blocks"]
    )
    windows = tuple(
        (parse_dt(item["start"]), parse_dt(item["end"])) for item in raw["free_windows"]
    )
    return Plan(
        plan_start=parse_dt(raw["plan_start"]),
        free_windows=windows,
        tasks=tasks,
        blocks=blocks,
    )


def build_extraction(raw: dict) -> Extraction:
    return Extraction(
        change_type=raw["change_type"],
        task_id=raw.get("task_id"),
        candidate_task_ids=tuple(raw.get("candidate_task_ids", ())),
        old_deadline=raw.get("old_deadline"),
        old_deadline_source=raw.get("old_deadline_source", "snapshot"),
        new_deadline=raw.get("new_deadline"),
        relative_date=raw.get("relative_date", False),
        timezone=raw.get("timezone", ""),
        evidence=dict(raw.get("evidence", {})),
    )


def _collapse(text: str) -> Tuple[str, List[int]]:
    """Collapse whitespace runs to one space, keeping a map back to original offsets."""
    chars: List[str] = []
    offsets: List[int] = []
    previous_space = True
    for index, char in enumerate(text):
        if char.isspace():
            if previous_space:
                continue
            chars.append(" ")
            offsets.append(index)
            previous_space = True
        else:
            chars.append(char)
            offsets.append(index)
            previous_space = False
    while chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), offsets


def locate_quote(text: str, quote: str) -> Optional[Tuple[int, int]]:
    """Return the original character range of ``quote`` inside ``text``.

    Exact match first. On failure only whitespace may differ: runs collapse to a
    single space and leading or trailing whitespace is dropped. Case, dashes and
    quotation marks are never normalised, truncated or fuzzy matched, and the
    match must be unique so the span can be shown back to the student.
    """
    if not quote:
        return None
    first = text.find(quote)
    if first != -1:
        if text.find(quote, first + 1) != -1:
            return None
        return first, first + len(quote)
    normalised_text, offsets = _collapse(text)
    normalised_quote, _ = _collapse(quote)
    if not normalised_quote:
        return None
    start = normalised_text.find(normalised_quote)
    if start == -1 or normalised_text.find(normalised_quote, start + 1) != -1:
        return None
    original_start = offsets[start]
    original_end = offsets[start + len(normalised_quote) - 1] + 1
    while original_start < original_end and text[original_start].isspace():
        original_start += 1
    while original_end > original_start and text[original_end - 1].isspace():
        original_end -= 1
    return original_start, original_end


def _build_mention(text: str, match) -> Optional[DateMention]:
    groups = match.groupdict()
    if groups.get("month") is not None and not groups["month"].isdigit():
        month = _MONTHS.get(groups["month"].lower())
        if month is None:
            return None
    else:
        month = int(groups["month"])
    try:
        value = date(int(groups["year"]), month, int(groups["day"]))
    except ValueError:
        return None
    end = match.end()
    parsed_clock = None
    clock_invalid = False
    clock = _TIME_AFTER.match(text, end)
    if clock is not None:
        hour = int(clock.group("hour"))
        minute = int(clock.group("minute"))
        meridiem = clock.group("meridiem")
        valid = 0 <= hour <= 23 and 0 <= minute <= 59
        if meridiem:
            marker = meridiem.lower().replace(".", "")
            if not 1 <= hour <= 12:
                valid = False
            elif marker == "pm" and hour != 12:
                hour += 12
            elif marker == "am" and hour == 12:
                hour = 0
        if valid:
            parsed_clock = time(hour, minute)
        else:
            clock_invalid = True
        end = clock.end()
    zone = None
    zone_match = _TIMEZONE_AFTER.match(text, end)
    if zone_match is not None:
        zone = zone_match.group("zone")
        end = zone_match.end()
    return DateMention(value, parsed_clock, match.start(), end, zone, clock_invalid)


def find_date_mentions(text: str) -> List[DateMention]:
    """Explicit dates in the formats supported by this version."""
    found: List[DateMention] = []
    for pattern in (_DAY_FIRST, _MONTH_FIRST, _ISO_DATE):
        for match in pattern.finditer(text):
            mention = _build_mention(text, match)
            if mention is not None:
                found.append(mention)
    found.sort(key=lambda item: (item.start, -(item.end - item.start)))
    kept: List[DateMention] = []
    for mention in found:
        if kept and mention.start < kept[-1].end:
            continue
        kept.append(mention)
    return kept


def _sentence_bounds(text: str, start: int, end: int) -> Tuple[int, int]:
    left = 0
    for match in _SENTENCE_END.finditer(text, 0, start):
        left = match.end()
    right = len(text)
    match = _SENTENCE_END.search(text, end)
    if match is not None:
        right = match.end()
    return left, right


def _role(text: str, mention: DateMention) -> Optional[str]:
    """Classify a stated date as the new one, the previous one, or unknown.

    A new-deadline cue only counts when it sits in the same sentence as the date
    and that sentence is actually about a deadline. A bare ``now`` is never a cue.
    """
    left, right = _sentence_bounds(text, mention.start, mention.end)
    window = text[left : mention.start].lower()
    sentence = text[left:right].lower()
    is_new = any(re.search(pattern, window) for pattern in _NEW_CUES) and any(
        re.search(pattern, sentence) for pattern in _DEADLINE_WORDS
    )
    is_old = any(re.search(pattern, window) for pattern in _OLD_CUES)
    if is_new and is_old:
        return None
    if is_new:
        return "new"
    if is_old:
        return "old"
    return None


def _split_title(title: str) -> Tuple[Optional[str], str]:
    match = _COURSE_CODE.search(title)
    if match is None:
        return None, _collapse(title)[0].lower()
    name = (title[: match.start()] + " " + title[match.end() :]).strip()
    return match.group(1).lower(), _collapse(name)[0].lower()


def _task_mentioned(task: Task, text: str) -> bool:
    lowered = _collapse(text)[0].lower()
    code, name = _split_title(task.title)
    if code and not re.search(r"\b%s\b" % re.escape(code), lowered):
        return False
    if name and name not in lowered:
        return False
    return bool(code or name)


def _quote_names_task(quote: str, task: Task) -> bool:
    lowered = _collapse(quote)[0].lower()
    code, name = _split_title(task.title)
    if code and re.search(r"\b%s\b" % re.escape(code), lowered):
        return True
    return bool(name) and name in lowered


def _check_stated_deadline(
    text: str,
    quote_span: Tuple[int, int],
    new_deadline: datetime,
    task: Task,
    timezone: str,
) -> Tuple[str, List[str]]:
    """The new deadline must be the date the notification states as the new one."""
    mentions = find_date_mentions(text)
    if not mentions:
        return STATUS_CLARIFY, ["the notification states no explicit date in a supported format"]
    roles = [(mention, _role(text, mention)) for mention in mentions]
    stated_new = [mention for mention, role in roles if role == "new"]
    if len(stated_new) != 1:
        return STATUS_CLARIFY, [
            "cannot tell which stated date is the new deadline (%d candidates)" % len(stated_new)
        ]
    target = stated_new[0]
    if target.clock_invalid:
        return STATUS_REJECTED, ["the stated time is not a valid clock time"]
    if target.value != new_deadline.date():
        if any(role == "old" and mention.value == new_deadline.date() for mention, role in roles):
            return STATUS_REJECTED, ["the previous deadline was quoted as the new deadline"]
        return STATUS_REJECTED, ["the new deadline is not stated in the notification"]
    if target.clock is not None:
        if target.clock != new_deadline.time():
            return STATUS_REJECTED, ["the stated time does not match the extracted deadline"]
    elif new_deadline.time() != task.deadline.time():
        return STATUS_REJECTED, [
            "no time is stated and the extracted time differs from the previous deadline"
        ]
    if target.zone is None:
        return STATUS_CLARIFY, ["the date fragment does not state a timezone"]
    if target.zone != timezone:
        return STATUS_REJECTED, ["the stated timezone does not match the plan"]
    if not (quote_span[0] <= target.start and target.end <= quote_span[1]):
        return STATUS_REJECTED, ["the new deadline quote does not cover the stated date"]
    return STATUS_OK, []


def validate(
    plan: Plan, timezone: str, notification_text: str, extraction: Extraction
) -> Tuple[str, List[str], Optional[str], Optional[datetime]]:
    """Gate the model output before any scheduling happens."""
    if extraction.change_type == "multiple_changes":
        return STATUS_CLARIFY, ["several changes in one notification are out of scope"], None, None

    spans: Dict[str, Tuple[int, int]] = {}
    for field_name, quote in extraction.evidence.items():
        span = locate_quote(notification_text, quote)
        if span is None:
            return (
                STATUS_REJECTED,
                ["quote for '%s' is not present in the notification" % field_name],
                None,
                None,
            )
        spans[field_name] = span
    missing = [name for name in (EVIDENCE_TASK, EVIDENCE_NEW_DEADLINE) if name not in spans]
    if missing:
        return STATUS_REJECTED, ["no evidence supplied for: %s" % ", ".join(missing)], None, None
    if extraction.old_deadline_source == "notification" and "old_deadline" not in extraction.evidence:
        return STATUS_REJECTED, ["old deadline is marked as quoted but no quote was supplied"], None, None

    if extraction.relative_date or extraction.new_deadline is None:
        return STATUS_CLARIFY, ["new deadline is relative or missing"], None, None
    if not extraction.timezone or extraction.timezone != timezone:
        return STATUS_CLARIFY, ["timezone is not explicit or does not match the plan"], None, None
    if extraction.task_id is None or len(extraction.candidate_task_ids) != 1:
        return (
            STATUS_CLARIFY,
            ["assignment is ambiguous: %d candidate tasks" % len(extraction.candidate_task_ids)],
            None,
            None,
        )
    if extraction.task_id not in extraction.candidate_task_ids:
        return STATUS_REJECTED, ["the selected task is not among the candidates"], None, None

    task = plan.tasks.get(extraction.task_id)
    if task is None:
        return STATUS_REJECTED, ["task '%s' is not in the plan" % extraction.task_id], None, None

    named = [tid for tid, candidate in plan.tasks.items() if _task_mentioned(candidate, notification_text)]
    if len(named) != 1:
        return STATUS_CLARIFY, [
            "the notification does not identify exactly one task in the snapshot (%d matched)"
            % len(named)
        ], None, None
    if named[0] != task.task_id:
        return STATUS_REJECTED, ["the selected task is not the one named in the notification"], None, None
    if not _quote_names_task(extraction.evidence[EVIDENCE_TASK], task):
        return STATUS_REJECTED, ["the task quote does not name the selected assignment"], None, None

    if extraction.old_deadline is not None and parse_dt(extraction.old_deadline) != task.deadline:
        return STATUS_REJECTED, ["old deadline does not match the plan snapshot"], None, None
    try:
        new_deadline = parse_dt(extraction.new_deadline)
    except ValueError:
        return STATUS_REJECTED, ["new deadline is not a valid timestamp"], None, None

    status, reasons = _check_stated_deadline(
        notification_text, spans[EVIDENCE_NEW_DEADLINE], new_deadline, task, timezone
    )
    if status != STATUS_OK:
        return status, reasons, None, None
    if new_deadline >= task.deadline:
        return STATUS_REJECTED, ["the new deadline is not earlier than the current deadline"], None, None
    return STATUS_OK, [], task.task_id, new_deadline


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


def _free_slots(plan: Plan, retained: List[Block]):
    slots = build_slots(plan.free_windows)
    return [
        slot
        for slot in slots
        if not any(_overlaps(slot.start, slot.end, block.start, block.end) for block in retained)
    ]


def _blocks_from(task_id: str, slots) -> List[Block]:
    return [Block(task_id=task_id, start=start, end=end) for start, end in merge_slots(slots)]


def repair(plan: Plan, task_id: str, new_deadline: datetime):
    """Local repair first; only then release unlocked study blocks and reschedule once.

    Locked and completed blocks are never released, not even when they belong to
    the task whose deadline moved: dropping them would silently delete work the
    student already committed to.
    """
    path = ["deadline_changed"]
    retained = [
        block
        for block in plan.blocks
        if block.locked
        or block.completed
        or not (block.task_id == task_id and block.end > new_deadline)
    ]
    remaining = plan.tasks[task_id].required_minutes - sum(
        block.minutes for block in retained if block.task_id == task_id
    )
    assigned, unassigned = schedule(
        [Request(task_id, remaining, new_deadline)], _free_slots(plan, retained)
    )
    if not unassigned:
        path += ["local_repair_sufficient", STATUS_VERIFIED]
        proposed = retained + _blocks_from(task_id, assigned.get(task_id, []))
        return path, proposed, []

    path += ["local_repair_insufficient", "rescheduled"]
    frozen = [block for block in plan.blocks if block.locked or block.completed]
    requests = []
    for task in plan.tasks.values():
        kept = sum(block.minutes for block in frozen if block.task_id == task.task_id)
        minutes = task.required_minutes - kept
        if minutes > 0:
            deadline = new_deadline if task.task_id == task_id else task.deadline
            requests.append(Request(task.task_id, minutes, deadline))
    assigned, unassigned = schedule(requests, _free_slots(plan, frozen))
    proposed = list(frozen)
    for tid in sorted(assigned):
        proposed += _blocks_from(tid, assigned[tid])
    path.append(STATUS_GAP if unassigned else STATUS_VERIFIED)
    return path, proposed, unassigned


def verify(plan: Plan, proposed: List[Block], deadlines: Dict[str, datetime]) -> Dict[str, object]:
    """Independent check of the hard constraints, separate from the scheduler."""
    ordered = sorted(proposed, key=lambda block: block.start)
    overlaps = [
        "%s/%s" % (earlier.task_id, later.task_id)
        for earlier, later in zip(ordered, ordered[1:])
        if earlier.end > later.start
    ]
    outside = [
        block.task_id
        for block in proposed
        if not any(start <= block.start and block.end <= end for start, end in plan.free_windows)
    ]
    late = [block.task_id for block in proposed if block.end > deadlines[block.task_id]]
    frozen = [block for block in plan.blocks if block.locked or block.completed]
    frozen_changed = [block.task_id for block in frozen if block not in proposed]
    remaining = {
        task.task_id: task.required_minutes
        - sum(block.minutes for block in proposed if block.task_id == task.task_id)
        for task in plan.tasks.values()
    }
    return {
        "overlap_violations": overlaps,
        "outside_free_windows": outside,
        "after_deadline": late,
        "frozen_changed": frozen_changed,
        "remaining_minutes": remaining,
        "hard_violations": len(overlaps) + len(outside) + len(late) + len(frozen_changed),
    }


def diff_blocks(plan: Plan, proposed: List[Block]) -> List[Dict[str, object]]:
    original: Dict[str, List[Tuple[datetime, datetime]]] = {}
    for block in plan.blocks:
        original.setdefault(block.task_id, []).append((block.start, block.end))
    updated: Dict[str, List[Tuple[datetime, datetime]]] = {}
    for block in proposed:
        updated.setdefault(block.task_id, []).append((block.start, block.end))
    moved = []
    for task_id in sorted(set(original) | set(updated)):
        before = sorted(original.get(task_id, []))
        after = sorted(updated.get(task_id, []))
        if before != after:
            moved.append(
                {
                    "task_id": task_id,
                    "from": ["%s/%s" % (_fmt(start), _fmt(end)) for start, end in before],
                    "to": ["%s/%s" % (_fmt(start), _fmt(end)) for start, end in after],
                }
            )
    return moved


def _last_end(blocks, task_id: str) -> Optional[datetime]:
    ends = [block.end for block in blocks if block.task_id == task_id]
    return max(ends) if ends else None


def slack_changes(
    plan: Plan,
    proposed: List[Block],
    deadlines: Dict[str, datetime],
    moved_ids: List[str],
    shortfalls: Dict[str, int],
) -> List[Dict[str, object]]:
    """Deadline buffer before and after the repair, for every task that moved.

    Slack is the deadline minus the end of the task's last scheduled block. When
    the task cannot be filled the after value is not applicable and the shortfall
    is reported instead.
    """
    report = []
    for task_id in moved_ids:
        task = plan.tasks[task_id]
        before_end = _last_end(plan.blocks, task_id)
        after_end = _last_end(proposed, task_id)
        shortfall = shortfalls.get(task_id, 0)
        report.append(
            {
                "task_id": task_id,
                "old_deadline": _fmt(task.deadline),
                "new_deadline": _fmt(deadlines[task_id]),
                "before_slack_minutes": None
                if before_end is None
                else int((task.deadline - before_end).total_seconds() // 60),
                "after_slack_minutes": None
                if after_end is None or shortfall
                else int((deadlines[task_id] - after_end).total_seconds() // 60),
                "gap_minutes": shortfall,
            }
        )
    return report


def run_case(case: dict) -> RepairResult:
    plan = build_plan(case["plan"])
    extraction = build_extraction(case["extraction"])
    status, reasons, task_id, new_deadline = validate(
        plan, case.get("timezone", "MYT"), case["notification_text"], extraction
    )
    if status != STATUS_OK:
        return RepairResult(
            case_id=case["case_id"],
            status=status,
            confirmable=False,
            path=[
                "deadline_changed",
                "clarification_required" if status == STATUS_CLARIFY else "evidence_rejected",
            ],
            reasons=reasons,
            proposed_blocks=[],
            moved=[],
            unassigned=[],
            gap_minutes=0,
            verification={},
            plan=plan,
        )

    path, proposed, unassigned = repair(plan, task_id, new_deadline)
    deadlines = {tid: task.deadline for tid, task in plan.tasks.items()}
    deadlines[task_id] = new_deadline
    verification = verify(plan, proposed, deadlines)
    moved = diff_blocks(plan, proposed)
    shortfalls = {tid: minutes for tid, minutes in unassigned}
    slack = slack_changes(
        plan, proposed, deadlines, [item["task_id"] for item in moved], shortfalls
    )

    if verification["hard_violations"]:
        return RepairResult(
            case_id=case["case_id"],
            status=STATUS_REJECTED,
            confirmable=False,
            path=path + ["hard_violation"],
            reasons=[
                "verifier reported %d hard constraint violation(s)" % verification["hard_violations"],
                "after_deadline=%s frozen_changed=%s overlap=%s outside=%s"
                % (
                    verification["after_deadline"],
                    verification["frozen_changed"],
                    verification["overlap_violations"],
                    verification["outside_free_windows"],
                ),
            ],
            proposed_blocks=[],
            moved=[],
            unassigned=[{"task_id": tid, "minutes": minutes} for tid, minutes in unassigned],
            gap_minutes=sum(minutes for _, minutes in unassigned),
            verification=verification,
            plan=plan,
            slack=[],
        )

    status = STATUS_GAP if unassigned else STATUS_VERIFIED
    return RepairResult(
        case_id=case["case_id"],
        status=status,
        confirmable=status == STATUS_VERIFIED,
        path=path,
        reasons=[],
        proposed_blocks=proposed,
        moved=moved,
        unassigned=[{"task_id": tid, "minutes": minutes} for tid, minutes in unassigned],
        gap_minutes=sum(minutes for _, minutes in unassigned),
        verification=verification,
        plan=plan,
        slack=slack,
    )


def accepted_snapshot(case: dict, result: RepairResult) -> Optional[Dict[str, object]]:
    """What a session may keep once the student accepts a repair.

    Anything that is not confirmable yields None, so a clarify, gap or hard-violation
    result can never be turned into an accepted plan.
    """
    if not result.confirmable:
        return None
    extraction = case["extraction"]
    return {
        "task_id": extraction["task_id"],
        "old_deadline": extraction["old_deadline"],
        "new_deadline": extraction["new_deadline"],
        "blocks": list(result.proposed_blocks),
        "moved": result.moved,
    }
