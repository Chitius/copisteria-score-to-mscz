"""Normalize MuseScore-hostile forward and tuplet-rest durations.

MuseScore 4 can abort while importing a ``<forward>`` that consumes the rest of a bar and is
immediately followed by ``<backup>`` when its duration is not on a quarter-beat grid.  It can also
abort on a tuplet rest whose duration is not representable as a plain rest (e.g. 1680 ticks at
10080 divisions).  Both are OMR/merge artifacts, not musical tuplets.
"""

from __future__ import annotations

from fractions import Fraction
from xml.etree import ElementTree

from ..core.document import Document
from ..core.note_values import NOTE_TYPE_BEATS
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


class NormalizeForwardDurations:
    spec = PassSpec(
        name="normalize_forward_durations",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("forward-durations",),
        description="round a bar-filling forward before backup to a MuseScore-safe grid and drop zero forwards",
        measure="zero-duration forwards or forward durations not on a quarter-beat grid",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part, _number, measure in doc.iter_part_measures():
            for child in list(measure):
                if child.tag != "forward":
                    continue
                dur_text = (child.findtext("duration") or "").strip()
                if dur_text == "0":
                    measure.remove(child)
                    changed += 1
            divisions = doc.effective_divisions(measure, part)
            quantum = max(1, int(round(divisions / 4.0)))
            children = list(measure)
            for index, child in enumerate(children[:-1]):
                if child.tag != "forward" or children[index + 1].tag != "backup":
                    continue
                duration = child.find("duration")
                if duration is None or not (duration.text or "").strip().isdigit():
                    continue
                value = int(duration.text)
                if value <= 0 or value % quantum == 0:
                    continue
                new_value = (value // quantum) * quantum
                duration.text = str(new_value)
                backup = children[index + 1].find("duration")
                if backup is not None and (backup.text or "").strip().isdigit():
                    backup.text = str(int(backup.text) - (value - new_value))
                changed += 1
        return PassResult(changed=changed)


class NormalizeTupletRests:
    spec = PassSpec(
        name="normalize_tuplet_rests",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("tuplet-rest-durations",),
        description="make a merge-created tuplet rest a plain grid rest",
        measure="tuplet-rest durations not representable as a plain rest",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part, _number, measure in doc.iter_part_measures():
            divisions = doc.effective_divisions(measure, part)
            quantum = max(1, int(round(divisions / 4.0)))
            tuplet_voices = {
                (note.findtext("staff") or "1", note.findtext("voice") or "1")
                for note in measure.findall("note")
                if note.find("rest") is None and note.find("time-modification") is not None
            }
            for note in measure.findall("note"):
                if note.find("rest") is None or note.find("time-modification") is None:
                    continue
                key = (note.findtext("staff") or "1", note.findtext("voice") or "1")
                if key in tuplet_voices:
                    continue
                duration = note.find("duration")
                if duration is None or not (duration.text or "").strip().isdigit():
                    continue
                value = int(duration.text)
                new_value = max(quantum, (value // quantum) * quantum)
                duration.text = str(new_value)
                note.remove(note.find("time-modification"))
                changed += 1
        return PassResult(changed=changed)


def _tuplet_rest_value(ticks: int, actual: int, normal: int, divisions: Fraction) -> tuple[str, int] | None:
    if ticks <= 0 or actual <= 0 or normal <= 0 or divisions <= 0:
        return None
    written = Fraction(ticks) * Fraction(actual, normal)
    for note_type, beats in NOTE_TYPE_BEATS.items():
        base = beats * divisions
        for dots in (0, 1):
            if base * (2 - Fraction(1, 2**dots)) == written:
                return note_type, dots
    return None


def _note_tuplet_ratio(note) -> tuple[int, int] | None:
    mod = note.find("time-modification")
    if mod is None:
        return None
    try:
        actual = int(mod.findtext("actual-notes") or 0)
        normal = int(mod.findtext("normal-notes") or 0)
    except ValueError:
        return None
    if actual <= 0 or normal <= 0:
        return None
    return actual, normal


class ConvertTupletForwards:
    spec = PassSpec(
        name="convert_tuplet_forwards",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("tuplet-forwards",),
        description="replace forwards inside open tuplet brackets with explicit tuplet rests",
        measure="forwards inside tuplet brackets replaceable by exact tuplet rests",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part, _number, measure in doc.iter_part_measures():
            divisions = Fraction(str(doc.effective_divisions(measure, part)))
            if divisions <= 0:
                continue
            open_brackets: dict[tuple[str, str], list[tuple[str, int, int]]] = {}
            last_voice_by_staff: dict[str, str] = {}
            for child in list(measure):
                if child.tag == "backup":
                    continue
                if child.tag == "forward":
                    staff = child.findtext("staff") or "1"
                    voice = child.findtext("voice") or last_voice_by_staff.get(staff) or "1"
                    stack = open_brackets.get((staff, voice)) or []
                    if not stack:
                        continue
                    dur_text = (child.findtext("duration") or "").strip()
                    if not dur_text.isdigit():
                        continue
                    ticks = int(dur_text)
                    _, actual, normal = stack[-1]
                    rest_val = _tuplet_rest_value(ticks, actual, normal, divisions)
                    if rest_val is None:
                        continue
                    note_type, dots = rest_val
                    rest_note = ElementTree.Element("note")
                    ElementTree.SubElement(rest_note, "rest")
                    ElementTree.SubElement(rest_note, "duration").text = str(ticks)
                    ElementTree.SubElement(rest_note, "voice").text = voice
                    ElementTree.SubElement(rest_note, "type").text = note_type
                    for _ in range(dots):
                        ElementTree.SubElement(rest_note, "dot")
                    tm = ElementTree.SubElement(rest_note, "time-modification")
                    ElementTree.SubElement(tm, "actual-notes").text = str(actual)
                    ElementTree.SubElement(tm, "normal-notes").text = str(normal)
                    if child.find("staff") is not None or staff != "1":
                        ElementTree.SubElement(rest_note, "staff").text = staff
                    pos = list(measure).index(child)
                    measure.remove(child)
                    measure.insert(pos, rest_note)
                    changed += 1
                    continue
                if child.tag != "note" or child.find("grace") is not None:
                    continue
                staff = child.findtext("staff") or "1"
                voice = child.findtext("voice") or "1"
                last_voice_by_staff[staff] = voice
                key = (staff, voice)
                ratio = _note_tuplet_ratio(child)
                tuplets = child.findall("notations/tuplet")
                for t in tuplets:
                    if t.get("type") == "start" and ratio is not None:
                        open_brackets.setdefault(key, []).append(
                            (t.get("number") or "1", ratio[0], ratio[1])
                        )
                for t in tuplets:
                    if t.get("type") == "stop":
                        num = t.get("number") or "1"
                        stack = open_brackets.get(key) or []
                        for idx in range(len(stack) - 1, -1, -1):
                            if stack[idx][0] == num:
                                stack.pop(idx)
                                break
        return PassResult(changed=changed)


NORMALIZE_FORWARDS = NormalizeForwardDurations()
NORMALIZE_TUPLET_RESTS = NormalizeTupletRests()
CONVERT_TUPLET_FORWARDS = ConvertTupletForwards()
