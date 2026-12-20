import type { LessonReadDTO } from "../../api/types";

export function participantIds(lesson: LessonReadDTO): string[] {
  const ids = lesson.participants?.flatMap((participant) => "id" in participant ? [participant.id] : []) ?? [];
  return ids.length ? ids : lesson.student ? [lesson.student.id] : [];
}

export function groupLabel(lesson: LessonReadDTO): string {
  const count = lesson.participant_count ?? 1;
  const last = count % 10;
  const suffix = count % 100 >= 11 && count % 100 <= 14 ? "учеников"
    : last === 1 ? "ученик" : last >= 2 && last <= 4 ? "ученика" : "учеников";
  return `👥 ${String(count)} ${suffix}`;
}
