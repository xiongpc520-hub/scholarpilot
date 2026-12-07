"""Deterministic slot scheduler for ScholarPilot plan repair.

Complexity: sorting tasks by deadline and slots by start costs O(n log n + s log s);
assignment is a single ordered scan over the slot list, so total time stays
O(n log n + s log s) and extra space is O(n + s). The bound depends on the scan
staying sequential: slots are consumed from a monotonic index and never revisited.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Sequence, Tuple

SLOT_MINUTES = 30


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Request:
    task_id: str
    minutes: int
    deadline: datetime


def build_slots(
    free_windows: Iterable[Tuple[datetime, datetime]],
    slot_minutes: int = SLOT_MINUTES,
) -> List[Slot]:
    step = timedelta(minutes=slot_minutes)
    slots: List[Slot] = []
    for start, end in sorted(free_windows):
        cursor = start
        while cursor + step <= end:
            slots.append(Slot(cursor, cursor + step))
            cursor += step
    slots.sort(key=lambda slot: slot.start)
    return slots


def schedule(
    requests: Sequence[Request], slots: Sequence[Slot]
) -> Tuple[Dict[str, List[Slot]], List[Tuple[str, int]]]:
    """Assign slots to requests by earliest deadline first.

    Slots are sorted by start, so the slots usable by a request (end <= deadline)
    form a prefix of the list. Requests are processed in deadline order and consume
    slots from a monotonic index, which keeps the pass linear after sorting.
    """
    ordered = sorted(requests, key=lambda request: (request.deadline, request.task_id))
    index = 0
    assignments: Dict[str, List[Slot]] = {}
    unassigned: List[Tuple[str, int]] = []
    for request in ordered:
        if request.minutes % SLOT_MINUTES:
            raise ValueError("minutes for %s must be a multiple of %d" % (request.task_id, SLOT_MINUTES))
        need = request.minutes // SLOT_MINUTES
        taken: List[Slot] = []
        while need > 0 and index < len(slots) and slots[index].end <= request.deadline:
            taken.append(slots[index])
            index += 1
            need -= 1
        if taken:
            assignments[request.task_id] = taken
        if need:
            unassigned.append((request.task_id, need * SLOT_MINUTES))
    return assignments, unassigned


def merge_slots(slots: Sequence[Slot]) -> List[Tuple[datetime, datetime]]:
    """Merge consecutive slots into blocks so plan diffs stay readable."""
    spans: List[Tuple[datetime, datetime]] = []
    for slot in sorted(slots, key=lambda item: item.start):
        if spans and spans[-1][1] == slot.start:
            spans[-1] = (spans[-1][0], slot.end)
        else:
            spans.append((slot.start, slot.end))
    return spans
