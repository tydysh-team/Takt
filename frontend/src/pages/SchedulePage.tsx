import { useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { skipToken, useQuery, useQueryClient } from "@tanstack/react-query";
import { Temporal } from "@js-temporal/polyfill";
import { Link, useSearchParams } from "react-router-dom";

import { ApiError, readableError } from "../api/client";
import { invalidateLessonRelated } from "../api/invalidation";
import { api, queryKeys } from "../api/queries";
import { PageHeader } from "../components/PageHeader";
import { Card } from "../components/ui/Card";
import { Dialog } from "../components/ui/Dialog";
import { Drawer } from "../components/ui/Drawer";
import { useToast } from "../components/ui/toast-context";
import { LessonDateInput } from "../features/lessons/LessonDateInput";
import { LessonTimePicker } from "../features/lessons/LessonTimePicker";
import { formatLessonDate, lessonFormErrors, parseLessonDate } from "../features/lessons/lesson-form-validation";
import { Alert, ErrorState, LoadingState } from "../components/ui/Feedback";
import { useAuth } from "../features/auth/auth-context";
import { LessonParticipants } from "../features/lessons/LessonParticipants";
import { groupLabel, participantIds } from "../features/lessons/lesson-participants";
import { LessonCreateForm, type StudentPickerState } from "../features/lessons/LessonCreateForm";
import { lessonActions } from "../features/lessons/lesson-actions";
import { describeSeriesConflicts, findLessonConflicts, formatConflictRange, seriesConflictCandidates } from "../features/lessons/conflict-check";
import { lessonStatus, lessonAttendanceLabel } from "../features/lessons/lesson-status";
import { subjectTone } from "../features/lessons/lesson-tone";
import { rescheduleConflicts } from "../features/lessons/reschedule-response";
import { scheduleCalendarItems, scheduleItemStatus, scheduleItemTitle, type ScheduleCalendarItem } from "../features/lessons/schedule-items";
import { studentScheduleConflictMessage } from "../features/lessons/student-conflict";
import { filterLessonsForSchedule, schedulePresentation, type SchedulePersonContext, type ScheduleViewContext } from "../features/lessons/schedule-context";
import { classifyStack, groupLessonStacks, stackDurationMinutes, type StackConflictKind } from "../features/lessons/schedule-groups";
import type {
  LessonCreatePayload,
  LessonConflict,
  LessonFormPayload,
  LessonReadDTO,
  LessonSeriesPayload,
  PersonScheduleItem,
} from "../api/types";
import { dayStartUtc, formatLessonDateTime, formatLessonTime, lessonStartUtc, localDate, weekDays } from "../shared/lesson-time";
import { DEFAULT_TIMEZONE } from "../shared/timezones";
import { periodFromSearch, periodSearch } from "../features/progress/period-url";
import { formatPeriodLabel } from "../features/progress/progress-format";

const monthNames = ["янв.", "февр.", "марта", "апр.", "мая", "июня", "июля", "авг.", "сент.", "окт.", "нояб.", "дек."];
const dayNames = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];
const dayShortNames = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];

function createWeekDays(now: string, offset: number, timezone: string) {
  return weekDays(now, offset, timezone).map((date, index) => ({
    short: dayShortNames[index], date: `${String(date.day)} ${monthNames[date.month - 1] ?? ""}`,
    iso: date.toString(), plainDate: date,
  }));
}

function timeToMinutes(time: string) {
  const [hours = 0, minutes = 0] = time.split(":").map(Number);
  return hours * 60 + minutes;
}

function safeDuration(value: unknown): number { return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 60; }

const CALENDAR_MINUTE_PX = 1.7;
const HOUR_HEIGHT = `${String(60 * CALENDAR_MINUTE_PX)}px` as const;
function lessonGridPosition(time: string, durationMinutes: number, calendarStartMinutes: number) {
  const [start] = time.split(" — ");
  let startMinutes = timeToMinutes(start ?? "08:00");
  if (startMinutes < calendarStartMinutes) startMinutes += 24 * 60;
  return {
    row: Math.max(2, Math.floor((startMinutes - calendarStartMinutes) / 60) + 2),
    offset: (startMinutes % 60) * CALENDAR_MINUTE_PX,
    duration: Math.max(durationMinutes * CALENDAR_MINUTE_PX, 42),
  };
}

function stackTimeRange(lessons: ScheduleCalendarItem[], timezone: string) {
  const start = Math.min(...lessons.map((lesson) => Date.parse(lesson.starts_at)));
  const end = Math.max(...lessons.map((lesson) => Date.parse(lesson.starts_at) + safeDuration(lesson.duration_minutes) * 60_000));
  const duration = Math.max(1, Math.round((end - start) / 60_000));
  return formatLessonTime(new Date(start).toISOString(), duration, timezone);
}

function lessonCountLabel(count: number) {
  const lastTwo = count % 100;
  const last = count % 10;
  if (last === 1 && lastTwo !== 11) return `${String(count)} урок`;
  if (last >= 2 && last <= 4 && (lastTwo < 12 || lastTwo > 14)) return `${String(count)} урока`;
  return `${String(count)} уроков`;
}

function intervalCountLabel(count: number) {
  const lastTwo = count % 100;
  const last = count % 10;
  if (last === 1 && lastTwo !== 11) return `${String(count)} занятый интервал`;
  if (last >= 2 && last <= 4 && (lastTwo < 12 || lastTwo > 14)) return `${String(count)} занятых интервала`;
  return `${String(count)} занятых интервалов`;
}

const statusLabels = {
  planned: "Запланировано",
  in_progress: "Идёт",
  completed: "Завершено",
  cancelled: "Отменено",
  unknown: "Статус неизвестен",
} as const;

function WarningIcon() {
  return <svg className="conflict-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 2.8 20h18.4L12 3Z" /><path d="M12 9.2v4.6M12 17.1v.1" /></svg>;
}

function personName(person: { first_name: string; last_name: string; middle_name: string | null } | null) {
  if (!person) return "";
  return person.first_name + " " + person.last_name;
}

function personFullName(person: { first_name: string; last_name: string; middle_name: string | null } | null) {
  if (!person) return "";
  return [person.last_name, person.first_name, person.middle_name].filter(Boolean).join(" ");
}

// ── Reschedule dialog state ────────────────────────────────────────────────
interface RescheduleState {
  lesson: LessonReadDTO;
  date: string;   // DD.MM.YYYY local
  time: string;   // HH:MM local
}

interface RescheduleConflictState {
  startsAt: string;
  conflicts: LessonConflict[];
}

// ── Series conflict confirmation state ────────────────────────────────────
interface SeriesConflictState {
  payload: LessonFormPayload;
  conflicts: string[];
}

interface ConflictDrawerState {
  lessons: ScheduleCalendarItem[];
  dateLabel: string;
  kind: StackConflictKind;
}

interface SchedulePageProps {
  viewedTeacher?: SchedulePersonContext;
  viewedStudent?: SchedulePersonContext;
}

export function SchedulePage({ viewedTeacher, viewedStudent }: SchedulePageProps = {}) {
  const { user } = useAuth();
  const { notify } = useToast();
  const queryClient = useQueryClient();
  const isTeacher = user?.role === "TEACHER";
  const viewContext = useMemo<ScheduleViewContext>(() => ({
    ...(viewedTeacher ? { teacher: viewedTeacher } : {}),
    ...(viewedStudent ? { student: viewedStudent } : {}),
  }), [viewedTeacher, viewedStudent]);
  const selectedPerson = viewedTeacher ?? viewedStudent;
  const [search] = useSearchParams();
  const period = !selectedPerson && user?.role === "STUDENT" ? periodFromSearch(search) : null;
  const presentation = schedulePresentation(user?.role, viewContext);
  const [selectedDay, setSelectedDay] = useState(0);
  const [weekOffset, setWeekOffset] = useState(0);
  const [createOpen, setCreateOpen] = useState(false);
  const [view, setView] = useState<"week" | "list">("week");
  const [showCancelled, setShowCancelled] = useState(true);
  const [selectedCalendarLessonId, setSelectedCalendarLessonId] = useState<string | null>(null);
  const [conflictDrawer, setConflictDrawer] = useState<ConflictDrawerState | null>(null);
  const [conflictPayload, setConflictPayload] = useState<LessonCreatePayload | null>(null);
  const [conflicts, setConflicts] = useState<LessonConflict[]>([]);
  const [conflictCheckError, setConflictCheckError] = useState<string | null>(null);
  const [createTimeError, setCreateTimeError] = useState<string | null>(null);
  const [checkingConflicts, setCheckingConflicts] = useState(false);
  const [now, setNow] = useState(() => new Date().toISOString());

  // US-05: reschedule dialog
  const [rescheduleState, setRescheduleState] = useState<RescheduleState | null>(null);
  const [rescheduleError, setRescheduleError] = useState<string | null>(null);
  const [rescheduleSubmitted, setRescheduleSubmitted] = useState(false);
  const rescheduleFieldErrors = lessonFormErrors({
    studentId: "selected", title: "selected", date: rescheduleState?.date ?? "", start: rescheduleState?.time ?? "",
  });
  const [rescheduleApplying, setRescheduleApplying] = useState(false);
  const [rescheduleConflict, setRescheduleConflict] = useState<RescheduleConflictState | null>(null);
  const reschedulePendingRef = useRef(false);

  // US-06: cancel confirmation dialog
  const [cancelTarget, setCancelTarget] = useState<LessonReadDTO | null>(null);
  const [cancelApplying, setCancelApplying] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelError, setCancelError] = useState<string | null>(null);

  // US-08: temporary attendance application state
  const [attendanceApplying, setAttendanceApplying] = useState<"present" | "absent" | "not_set" | null>(null);

  // US-09: series conflict confirmation (instead of hard-block)
  const [seriesConflict, setSeriesConflict] = useState<SeriesConflictState | null>(null);

  useEffect(() => {
    const timer = window.setInterval(() => { setNow(new Date().toISOString()); }, 60_000);
    return () => { window.clearInterval(timer); };
  }, []);

  const profile = useQuery({ queryKey: queryKeys.profile, queryFn: api.profile, enabled: Boolean(user) });
  const timezone = profile.data?.timezone ?? DEFAULT_TIMEZONE;
  const days = useMemo(() => createWeekDays(now, weekOffset, timezone), [now, weekOffset, timezone]);
  const weekFilters = useMemo(() => {
    const first = days[0];
    const last = days[6];
    if (!first || !last) throw new Error("Calendar week is incomplete");
    return {
      date_from: dayStartUtc(first.plainDate, timezone),
      date_to: dayStartUtc(last.plainDate.add({ days: 1 }), timezone),
    };
  }, [days, timezone]);

  const lessonFilters = period ?? weekFilters;
  const lessons = useQuery<LessonReadDTO[] | PersonScheduleItem[]>({
    queryKey: selectedPerson
      ? queryKeys.personSchedule(user?.role ?? "unknown", selectedPerson.id, lessonFilters.date_from, lessonFilters.date_to)
      : queryKeys.lessons(lessonFilters.date_from, lessonFilters.date_to),
    queryFn: () => selectedPerson
      ? api.personSchedule(selectedPerson.id, lessonFilters)
      : api.searchLessons(lessonFilters),
    enabled: Boolean(user && profile.data),
    retry: false,
    staleTime: 30_000,
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
  });
  const nextLessonQuery = useQuery({
    queryKey: queryKeys.nextLesson,
    queryFn: () => api.searchLessons(),
    enabled: Boolean(user && profile.data && !selectedPerson && !period),
    retry: false,
    staleTime: 30_000,
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
  });
  const students = useQuery({ queryKey: queryKeys.teacherStudents, queryFn: api.teacherStudents, enabled: isTeacher });
  const studentsState: StudentPickerState = students.isLoading
    ? "loading"
    : students.isError
      ? "error"
      : (students.data?.length ?? 0) === 0
        ? "empty"
        : "ready";
  function conflictItems(error: unknown): LessonConflict[] {
    if (!(error instanceof ApiError) || error.status !== 409 || error.code !== "lesson_time_conflict" || !error.context) return [];
    const value = error.context.conflicts;
    return Array.isArray(value) ? value.filter((item): item is LessonConflict => Boolean(item) && typeof item === "object" && "title" in item) : [];
  }

  function seriesConflictItems(error: unknown): string[] {
    if (!(error instanceof ApiError) || error.status !== 409 || error.code !== "lesson_time_conflict" || !error.context) return [];
    return describeSeriesConflicts(seriesConflictCandidates(error.context.conflicts), timezone);
  }

  async function requestCreate(formPayload: LessonFormPayload, confirm_conflict = false) {
    setConflictCheckError(null);
    setCreateTimeError(null);
    setCheckingConflicts(true);
    try {
      const { recurrence, ...basePayload } = formPayload;
      if (recurrence) {
        const payload: LessonSeriesPayload = {
          ...basePayload,
          recurrence: "weekly",
          count: recurrence.count,
          confirm_conflict,
        };
        try {
          await api.createLessonSeries(payload);
          setCreateOpen(false);
          notify("Серия занятий успешно создана");
          await invalidateLessonRelated(queryClient, "TEACHER", formPayload.student_ids ?? formPayload.student_id);
        } catch (error) {
          const seriesConflicts = seriesConflictItems(error);
          if (seriesConflicts.length && !confirm_conflict) {
            setSeriesConflict({ payload: formPayload, conflicts: seriesConflicts });
          } else throw error;
        }
      } else {
        await api.createLesson({ ...basePayload, confirm_conflict });
        setCreateOpen(false);
        notify("Занятие успешно создано");
        await invalidateLessonRelated(queryClient, "TEACHER", formPayload.student_ids ?? formPayload.student_id);
      }
    } catch (error) {
      const studentConflict = studentScheduleConflictMessage(error, timezone);
      const conflicts = conflictItems(error);
      if (studentConflict) {
        setConflictPayload(null);
        setConflicts([]);
        setSeriesConflict(null);
        setCreateTimeError(studentConflict);
      } else if (conflicts.length && !confirm_conflict) {
        setConflictPayload({ ...formPayload });
        setConflicts(conflicts);
      } else if (error instanceof ApiError && error.code === "lesson_start_in_past") {
        setCreateTimeError("Время занятия должно быть в будущем.");
      } else setConflictCheckError(readableError(error));
    } finally {
      setCheckingConflicts(false);
    }
  }

  // ── US-05: Reschedule helpers ──────────────────────────────────────────
  function openReschedule(lesson: LessonReadDTO) {
    const local = Temporal.Instant.from(lesson.starts_at).toZonedDateTimeISO(timezone);
    setRescheduleState({
      lesson,
      date: formatLessonDate(local.toPlainDate().toString()),
      time: local.toPlainTime().toString({ smallestUnit: "minute" }),
    });
    setSelectedCalendarLessonId(null);
    setRescheduleError(null);
    setRescheduleSubmitted(false);
    setRescheduleConflict(null);
  }

  async function applyReschedule(confirmConflict = false) {
    if (!rescheduleState || reschedulePendingRef.current) return;
    const { lesson, date, time } = rescheduleState;
    setRescheduleSubmitted(true);
    const isoDate = parseLessonDate(date);
    if (!isoDate || rescheduleFieldErrors.date || rescheduleFieldErrors.start) return;
    reschedulePendingRef.current = true;
    setRescheduleApplying(true);
    try {
      const newStartsAt = lessonStartUtc(isoDate, time, timezone);
      if (confirmConflict && rescheduleConflict?.startsAt !== newStartsAt) {
        setRescheduleConflict(null);
        return;
      }
      setRescheduleError(null);
      try {
        await api.rescheduleLesson(lesson.id, newStartsAt, confirmConflict);
        notify("Занятие перенесено");
        setRescheduleConflict(null);
        setRescheduleState(null);
        setSelectedCalendarLessonId(null);
        await invalidateLessonRelated(queryClient, isTeacher ? "TEACHER" : "STUDENT", participantIds(lesson));
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) {
          void queryClient.invalidateQueries({ queryKey: ["lessons"] });
        }
        const conflicts = rescheduleConflicts(error);
        const studentConflict = studentScheduleConflictMessage(error, timezone);
        if (studentConflict) {
          setRescheduleConflict(null);
          setRescheduleError(studentConflict);
        } else if (conflicts !== null && !confirmConflict) {
          setRescheduleConflict({ startsAt: newStartsAt, conflicts });
        } else {
          setRescheduleConflict(null);
          setRescheduleError(error instanceof ApiError && error.code === "lesson_start_in_past"
            ? "Новое время должно быть в будущем."
            : readableError(error));
        }
      }
    } catch {
      setRescheduleError("Некорректная дата или время в этом часовом поясе.");
    } finally {
      reschedulePendingRef.current = false;
      setRescheduleApplying(false);
    }
  }

  // US-06: cancel with confirmation
  function applyCancel() {
    if (!cancelTarget) return;
    const target = cancelTarget;
    setCancelApplying(true);
    void api.cancelLesson(target.id, cancelReason.trim() || null).then(async () => {
      notify("Занятие отменено");
      setCancelTarget(null);
      setCancelReason("");
      setCancelError(null);
      setSelectedCalendarLessonId(null);
      await invalidateLessonRelated(queryClient, isTeacher ? "TEACHER" : "STUDENT", participantIds(target));
    }).catch((error: unknown) => {
      setCancelError(readableError(error));
      if (error instanceof ApiError && error.status === 409) {
        void queryClient.invalidateQueries({ queryKey: ["lessons"] });
      }
    }).finally(() => {
      setCancelApplying(false);
    });
  }

  function applyAttendance(lesson: LessonReadDTO, attendance: "present" | "absent" | "not_set", studentId?: string) {
    setAttendanceApplying(attendance);
    void api.updateLessonAttendance(lesson.id, attendance, studentId)
      .then(async () => {
        notify("Посещаемость обновлена");
        await invalidateLessonRelated(queryClient, isTeacher ? "TEACHER" : "STUDENT", studentId ?? participantIds(lesson));
      })
      .catch((error: unknown) => {
        setConflictCheckError(readableError(error));
        if (error instanceof ApiError && error.status === 409) {
          void queryClient.invalidateQueries({ queryKey: ["lessons"] });
        }
      })
      .finally(() => {
        setAttendanceApplying(null);
      });
  }

  const selectedDate = days[selectedDay]?.iso ?? days[0]?.iso ?? "";
  const visibleItems = useMemo(
    () => selectedPerson
      ? scheduleCalendarItems(lessons.data ?? [], lessonFilters.date_from)
      : scheduleCalendarItems(filterLessonsForSchedule((lessons.data ?? []) as LessonReadDTO[], user?.role, viewContext, user?.id)),
    [lessons.data, user?.role, user?.id, viewContext, selectedPerson, lessonFilters.date_from],
  );
  const displayedItems = useMemo(
    () => showCancelled
      ? visibleItems
      : visibleItems.filter((lesson) => scheduleItemStatus(lesson) !== "cancelled"),
    [visibleItems, showCancelled],
  );
  // Cancelled lessons never count as scheduled work, even when they stay visible.
  const scheduledLessonCount = useMemo(
    () => visibleItems.filter((lesson) => scheduleItemStatus(lesson) !== "cancelled").length,
    [visibleItems],
  );

  const visibleLessons = useMemo(() => displayedItems
    .filter((lesson) => period !== null || localDate(lesson.starts_at, timezone) === selectedDate)
    .sort((a, b) => Date.parse(a.starts_at) - Date.parse(b.starts_at) || a.id.localeCompare(b.id)), [displayedItems, period, selectedDate, timezone]);
  const selectedSummary = displayedItems.find((lesson): lesson is LessonReadDTO & { type: "lesson" } => lesson.type === "lesson" && lesson.id === selectedCalendarLessonId) ?? null;
  const lessonDetails = useQuery({
    queryKey: ["lessons", "detail", selectedCalendarLessonId],
    queryFn: selectedCalendarLessonId ? () => api.lesson(selectedCalendarLessonId) : skipToken,
    enabled: Boolean(selectedCalendarLessonId && (selectedSummary?.participant_count ?? 1) > 1),
  });
  const selectedCalendarLesson = lessonDetails.data?.id === selectedCalendarLessonId ? lessonDetails.data : selectedSummary;
  const selectedLessonHasConflict = selectedCalendarLesson && lessonStatus(selectedCalendarLesson) !== "cancelled"
    ? findLessonConflicts({ startsAt: selectedCalendarLesson.starts_at, durationMinutes: selectedCalendarLesson.duration_minutes }, displayedItems.filter((lesson) => localDate(lesson.starts_at, timezone) === localDate(selectedCalendarLesson.starts_at, timezone) && scheduleItemStatus(lesson) !== "cancelled").map((lesson) => ({ id: lesson.id, title: scheduleItemTitle(lesson), startsAt: lesson.starts_at, durationMinutes: lesson.duration_minutes })), selectedCalendarLesson.id).length > 0
    : false;
  const overlappingLessonIds = useMemo(() => {
    const active = visibleLessons.filter((lesson) => scheduleItemStatus(lesson) !== "cancelled");
    return new Set(groupLessonStacks(active)
      .filter((stack) => stack.lessons.length > 1)
      .flatMap((stack) => stack.lessons.map((lesson) => lesson.id)));
  }, [visibleLessons]);

  const nextLesson = useMemo(() => (selectedPerson
    ? visibleItems
    : scheduleCalendarItems(filterLessonsForSchedule(nextLessonQuery.data ?? [], user?.role, viewContext, user?.id)))
    .filter((lesson) => scheduleItemStatus(lesson) === "planned")
    .sort((a, b) => Date.parse(a.starts_at) - Date.parse(b.starts_at))[0] ?? null, [nextLessonQuery.data, user?.role, user?.id, viewContext, selectedPerson, visibleItems]);
  const calendarBounds = useMemo(() => {
    const starts = displayedItems.map((lesson) => {
      const local = Temporal.Instant.from(lesson.starts_at).toZonedDateTimeISO(timezone);
      return local.hour * 60 + local.minute;
    });
    const ends = displayedItems.map((lesson, index) => (starts[index] ?? 8 * 60) + safeDuration(lesson.duration_minutes));
    const startMinutes = Math.min(8 * 60, ...starts.map((value) => Math.floor(value / 60) * 60));
    const endMinutes = Math.max(21 * 60, ...ends.map((value) => Math.ceil(value / 60) * 60));
    return { startMinutes, hourCount: Math.max(1, Math.ceil((endMinutes - startMinutes) / 60)) };
  }, [displayedItems, timezone]);
  const weekLabel = `${days[0]?.date ?? ""} — ${days[6]?.date ?? ""} ${String(days[6]?.plainDate.year ?? "")}`;

  // Computed status of selected lesson
  const selectedStatus = selectedCalendarLesson ? lessonStatus(selectedCalendarLesson) : null;
  const selectedActions = lessonActions(selectedStatus, isTeacher);

  const heading = <PageHeader
    eyebrow="Расписание"
    title={presentation.title}
    description={period ? "Занятия за период, выбранный в прогрессе." : presentation.description}
    action={period
      ? <Link className="back-link schedule-context-link" to={"/progress?" + periodSearch(period)}>К моему прогрессу</Link>
      : presentation.showPersonalScheduleLink
        ? <Link className="back-link schedule-context-link" to="/schedule">К моему расписанию</Link>
        : undefined}
  />;
  if (profile.isLoading) return <LoadingState label="Загружаем часовой пояс…" />;
  if (profile.isError && !profile.data) return <ErrorState message={readableError(profile.error)} onRetry={() => { void profile.refetch(); }} />;
  // A failed schedule request must never fall through to the "successful empty
  // schedule" UI: hide the calendar, summary and counters until it succeeds.
  if (lessons.isLoading) {
    return <>
      {heading}
      <LoadingState label="Загружаем расписание…" />
    </>;
  }
  if (lessons.isError && !lessons.data) {
    return <>
      {heading}
      <ErrorState message={readableError(lessons.error)} onRetry={() => { void lessons.refetch(); }} />
    </>;
  }

  return <>
    {profile.isError || lessons.isError ? <Alert tone="error">Не удалось обновить расписание. <button type="button" onClick={() => { if (profile.isError) void profile.refetch(); if (lessons.isError) void lessons.refetch(); }}>Повторить</button></Alert> : null}
    <div className="schedule-page-heading">
      {heading}
      <div className="schedule-summary-grid">
        <Card className="summary-card"><span>{period ? "Занятий за период" : "Занятий на неделе"}</span><strong>{period ? visibleItems.length : scheduledLessonCount}</strong><small>{selectedPerson ? "в расписании выбранного человека" : isTeacher ? "запланировано вами" : "в вашем расписании"}</small></Card>
        {!period ? <Card className="summary-card summary-card--accent"><span>Ближайшее занятие</span><strong>{nextLessonQuery.isLoading ? "Загружаем…" : nextLessonQuery.isError && !nextLessonQuery.data ? "Не удалось загрузить" : nextLesson ? formatLessonDateTime(nextLesson.starts_at, timezone) : "Нет занятий"}</strong><small>{nextLessonQuery.isError ? <button className="summary-card__retry" type="button" onClick={() => { void nextLessonQuery.refetch(); }}>Повторить</button> : nextLesson ? nextLesson.type === "busy" ? "Занят" : `${nextLesson.title} — ${isTeacher && (nextLesson.participant_count ?? 1) > 1 ? groupLabel(nextLesson) : personName(isTeacher ? nextLesson.student : nextLesson.teacher)}` : "Пока занятий нет"}</small></Card> : null}
      </div>
    </div>
    <div className="schedule-controls"><div className="schedule-view-actions">{period ? <Link className="back-link" to="/schedule">К недельному расписанию</Link> : <><div className="schedule-week-switcher"><button className="icon-button control-icon-button schedule-week-button" type="button" aria-label="Предыдущая неделя" onClick={() => { setWeekOffset((value) => value - 1); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m14.5 6-6 6 6 6" /></svg></button><strong>{weekLabel}</strong><button className="icon-button control-icon-button schedule-week-button" type="button" aria-label="Следующая неделя" onClick={() => { setWeekOffset((value) => value + 1); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9.5 6 6 6-6 6" /></svg></button></div><div className="schedule-view-toggle"><button className={view === "week" ? "schedule-view-toggle--active" : ""} type="button" onClick={() => { setView("week"); }}>Неделя</button><button className={view === "list" ? "schedule-view-toggle--active" : ""} type="button" onClick={() => { setView("list"); }}>Список</button></div></>}<label className="schedule-cancelled-toggle"><input type="checkbox" checked={showCancelled} onChange={(event) => { setShowCancelled(event.target.checked); }} /> Отменённые</label>{isTeacher ? <button className="button button--primary" type="button" onClick={() => { setCreateOpen(true); }}>＋ Создать занятие</button> : null}</div></div>
    {!period && view === "week" ? <Card className="schedule-calendar-card"><div className="schedule-calendar" style={{ "--schedule-hours": calendarBounds.hourCount, "--schedule-hour-height": HOUR_HEIGHT, gridTemplateColumns: "64px repeat(7, minmax(112px, 1fr))", gridTemplateRows: `48px repeat(${String(calendarBounds.hourCount)}, ${HOUR_HEIGHT})` } as CSSProperties}><div className="schedule-calendar__corner">Время</div>{days.map((day, index) => <button key={day.iso} type="button" className={selectedDay === index ? "schedule-calendar__day schedule-calendar__day--active" : "schedule-calendar__day"} onClick={() => { setSelectedDay(index); }}><strong>{dayNames[index]}</strong><span>{day.date}</span></button>)}{Array.from({ length: calendarBounds.hourCount }, (_, index) => <div className="schedule-calendar__hour" style={{ gridRow: index + 2 }} key={`hour-${String(index)}`}>{String((calendarBounds.startMinutes / 60 + index) % 24).padStart(2, "0")}:00</div>)}{Array.from({ length: calendarBounds.hourCount * 7 }, (_, index) => <div className="schedule-calendar__cell" style={{ gridColumn: (index % 7) + 2, gridRow: Math.floor(index / 7) + 2 }} key={`cell-${String(index)}`} />)}{days.map((day, dayIndex) => {
  const dayLessons = displayedItems.filter((lesson) => localDate(lesson.starts_at, timezone) === day.iso);
  const stacks = groupLessonStacks(dayLessons);
  return stacks.map((stack) => {
    const first = stack.lessons[0];
    if (!first) return null;

    const info = classifyStack(stack);
    const isGroup = stack.lessons.length > 1;
    const cancelledIds = new Set(info.cancelledLessons.map((lesson) => lesson.id));
    const primaryId = info.countedLessons[0]?.id ?? first.id;
    const duration = stackDurationMinutes(stack);
    const range = stackTimeRange(stack.lessons, timezone);
    const position = lessonGridPosition(range, duration, calendarBounds.startMinutes);
    const selected = !isGroup && selectedCalendarLessonId === first.id;
    const shortLesson = duration < 45;
    const openStack = () => {
      setConflictDrawer({ lessons: stack.lessons, dateLabel: `${dayNames[dayIndex] ?? ""}, ${day.date}`, kind: info.kind });
    };
    const toggleLesson = () => {
      if (first.type === "busy") return;
      const next = selected ? null : first.id;
      setSelectedCalendarLessonId(next);
    };
    const handleKeyDown = (event: KeyboardEvent<HTMLElement>) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        if (isGroup) openStack(); else toggleLesson();
      }
    };
    const positionStyle = {
      gridColumn: dayIndex + 2,
      gridRow: `${String(position.row)} / span 1`,
      height: `${String(position.duration)}px`,
      marginTop: `${String(position.offset)}px`,
      alignSelf: "start" as const,
    };

    if (isGroup) {
      const compact = position.duration < 96;
      const calm = info.kind !== "warning";
      // Cards up to one hour cannot list every overlapping lesson without
      // clipping the last title, so cap the list and mark the remainder.
      const dense = stack.lessons.length > 2 && duration <= 60;
      const shownLessons = dense ? stack.lessons.slice(0, 2) : stack.lessons;
      return <article
        key={stack.id}
        role="button"
        tabIndex={0}
        className={`schedule-stack${calm ? " schedule-stack--calm" : ""}${compact ? " schedule-stack--compact" : ""}`}
        style={{ ...positionStyle, marginLeft: ".3rem", width: "calc(100% - 1.1rem)" }}
        title={info.kind === "warning" ? `Открыть ${lessonCountLabel(info.counted)} в одно время` : "Открыть занятия в это время"}
        aria-haspopup="dialog"
        onClick={openStack}
        onKeyDown={handleKeyDown}
      >
        <span className="schedule-stack__top">
          {info.kind === "warning" ? (
            <span className="schedule-stack__badge schedule-stack__badge--alert"><WarningIcon />Пересечение</span>
          ) : info.kind === "neutral" ? (
            <span className="schedule-stack__badge schedule-stack__badge--calm">Пересечение</span>
          ) : (
            <span className="schedule-stack__kicker schedule-stack__kicker--calm">Занятия</span>
          )}
        </span>
        <span className="schedule-stack__items">
          {shownLessons.map((lesson) => {
            const cancelled = cancelledIds.has(lesson.id);
            return (
              <span className={`schedule-stack__item schedule-stack__item--${lesson.type === "busy" ? "busy" : cancelled ? "cancelled" : subjectTone(lesson.title)} schedule-stack__item--status-${scheduleItemStatus(lesson)}${!cancelled && lesson.id === primaryId ? " schedule-stack__item--primary" : ""}`} key={lesson.id} aria-label={lesson.type === "busy" ? "Занят" : `Статус: ${statusLabels[lessonStatus(lesson)]}`}>
                <strong>{scheduleItemTitle(lesson)}</strong>
                {lesson.type === "busy" ? <small>{formatLessonTime(lesson.starts_at, lesson.duration_minutes, timezone)}</small> : !cancelled ? <small className="schedule-status-label">{statusLabels[lessonStatus(lesson)]}</small> : null}
                {cancelled ? <em className="schedule-stack__cancelled-tag">Отменено</em> : null}
              </span>
            );
          })}
          {dense ? <span className="schedule-stack__more" aria-hidden="true">…</span> : null}
        </span>
        <span className="schedule-stack__hint">{info.kind === "warning" ? "Открыть все →" : "Открыть →"}</span>
        <span className="schedule-card-help" aria-hidden="true">?</span>
      </article>;
    }

    if (first.type === "busy") return <article
      key={first.id}
      className={`schedule-event schedule-event--busy${shortLesson ? " schedule-event--short" : ""}`}
      style={{ ...positionStyle, marginLeft: ".3rem", width: "calc(100% - .6rem)", zIndex: 3 }}
      aria-label={`Занят. ${range}`}
    >
      <span className="schedule-event__title"><strong>Занят</strong></span>
      <span className="schedule-event__foot"><small>{range}</small></span>
    </article>;

    const cancelled = lessonStatus(first) === "cancelled";
    return <article
      key={first.id}
      role="button"
      tabIndex={0}
      className={`schedule-event schedule-event--${subjectTone(first.title)} schedule-event--status-${lessonStatus(first)}${shortLesson ? " schedule-event--short" : ""}${cancelled ? " schedule-event--cancelled" : ""}${selected ? " schedule-event--selected" : ""}`}
      style={{ ...positionStyle, marginLeft: ".3rem", width: "calc(100% - .6rem)", zIndex: selected ? 8 : 3 }}
      aria-pressed={selected}
      title="Показать детали занятия"
      aria-label={`${first.title}. Статус: ${statusLabels[lessonStatus(first)]}. Показать детали`}
      onClick={toggleLesson}
      onKeyDown={handleKeyDown}
    >
      <span className="schedule-event__title">
        <strong>{first.title}</strong>
        {cancelled ? <em className="schedule-event__cancelled-tag">Отменено</em> : null}
      </span>
      <span>{isTeacher && (first.participant_count ?? 1) > 1 ? groupLabel(first) : personName(isTeacher ? first.student : first.teacher)}</span>
      {!isTeacher && (first.participant_count ?? 1) > 1 ? <small>Групповое занятие</small> : null}
      <span className="schedule-event__foot"><small>{range}</small></span>
      {cancelled ? null : <small className="schedule-status-label">{statusLabels[lessonStatus(first)]}</small>}
      <span className="schedule-card-help" aria-hidden="true">?</span>
    </article>;
  });
})}</div></Card> : <Card className="schedule-list-view">{!period ? <div className="schedule-list-days" role="tablist" aria-label="Дни недели">{days.map((day, index) => <button key={`list-${day.iso}`} type="button" role="tab" aria-selected={selectedDay === index} className={selectedDay === index ? "schedule-day schedule-day--active" : "schedule-day"} onClick={() => { setSelectedDay(index); }}><span>{day.short}</span><strong>{day.date.split(" ")[0]}</strong><small>{day.date.split(" ")[1]}</small></button>)}</div> : null}<div className="schedule-list"><div className="schedule-list-day-heading">{period ? <strong>{formatPeriodLabel(period, timezone)}</strong> : <><strong>{dayNames[selectedDay]}</strong><span>{days[selectedDay]?.date}</span></>}</div>{visibleLessons.length ? visibleLessons.map((lesson) => {
  if (lesson.type === "busy") return <article className="lesson-card lesson-card--busy" key={lesson.id} aria-label={`Занят. ${formatLessonTime(lesson.starts_at, lesson.duration_minutes, timezone)}`}>
    <time>{formatLessonTime(lesson.starts_at, lesson.duration_minutes, timezone)}</time>
    <div><strong>Занят</strong></div>
  </article>;
  const cancelled = lessonStatus(lesson) === "cancelled";
  const overlapping = overlappingLessonIds.has(lesson.id);
  return <article role="button" tabIndex={0} title="Нажмите, чтобы открыть описание занятия" aria-label={`${lesson.title}. Статус: ${statusLabels[lessonStatus(lesson)]}. Показать детали`} className={`lesson-card lesson-card--${subjectTone(lesson.title)} lesson-card--status-${lessonStatus(lesson)}${overlapping ? " lesson-card--overlap" : ""}${cancelled ? " lesson-card--cancelled" : ""}`} key={lesson.id} onClick={() => { setSelectedCalendarLessonId(lesson.id); }} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setSelectedCalendarLessonId(lesson.id); } }}>
    <time>{formatLessonTime(lesson.starts_at, lesson.duration_minutes, timezone)}</time>
    <div><strong>{lesson.title}</strong>{period ? <span>{formatLessonDateTime(lesson.starts_at, timezone)}</span> : null}<span>{isTeacher ? (lesson.participant_count ?? 1) > 1 ? groupLabel(lesson) : `Ученик: ${personName(lesson.student)}` : `Преподаватель: ${personName(lesson.teacher)}${(lesson.participant_count ?? 1) > 1 ? " · Групповое занятие" : ""}`}</span></div>
    {cancelled ? <small className="lesson-cancelled-badge">Отменено</small> : overlapping ? <small className="lesson-overlap-badge">Пересечение</small> : <small className="schedule-status-label">{statusLabels[lessonStatus(lesson)]}</small>}
    <span className="schedule-card-help" aria-hidden="true">?</span>
  </article>;
}) : <div className="schedule-empty">{period ? "За выбранный период занятий нет" : selectedPerson ? "В Takt нет занятий на этот день" : "На этот день занятий нет"}</div>}</div></Card>}

    {/* ── Lesson details ─────────────────────────────────────────────── */}
    <Dialog open={Boolean(selectedCalendarLesson)} title={selectedCalendarLesson?.title ?? "Детали занятия"} description="Подробная информация о занятии" onClose={() => { setSelectedCalendarLessonId(null); }}>
      {selectedCalendarLesson ? <div className="selected-lesson-details" aria-live="polite">
      <dl>
        {(selectedCalendarLesson.participant_count ?? 1) === 1 ? <div><dt>Ученик</dt><dd>{personFullName(selectedCalendarLesson.student)}</dd></div> : null}
        <div><dt>Преподаватель</dt><dd>{personFullName(selectedCalendarLesson.teacher)}</dd></div>
        <div><dt>Название</dt><dd>{selectedCalendarLesson.title}</dd></div>
        {(selectedCalendarLesson.participant_count ?? 1) > 1 ? <div><dt>Длительность</dt><dd>{selectedCalendarLesson.duration_minutes} минут</dd></div> : null}
        <div><dt>Время</dt><dd>{formatLessonDateTime(selectedCalendarLesson.starts_at, timezone)} — {formatLessonTime(selectedCalendarLesson.starts_at, selectedCalendarLesson.duration_minutes, timezone).split(" — ")[1]}</dd></div>
        {selectedLessonHasConflict ? <div><dt>Расписание</dt><dd><span className="lesson-overlap-badge">Пересекается с другим занятием</span></dd></div> : null}
        <div><dt>Статус</dt><dd>{selectedStatus === null ? "Статус неизвестен" : statusLabels[selectedStatus]}</dd></div>
        {!isTeacher || (selectedCalendarLesson.participant_count ?? 1) === 1 ? <div><dt>Посещение</dt><dd>{lessonAttendanceLabel(selectedCalendarLesson)}</dd></div> : null}
        {selectedCalendarLesson.is_rescheduled ? <div><dt>Изменения</dt><dd>Перенесено</dd></div> : null}
        {selectedCalendarLesson.cancellation_reason ? <div><dt>Причина отмены</dt><dd>{selectedCalendarLesson.cancellation_reason}</dd></div> : null}
      </dl>
      {selectedCalendarLesson.description ? <section className="selected-lesson-details__description"><h3>Описание</h3><p>{selectedCalendarLesson.description}</p></section> : null}

      {(selectedCalendarLesson.participant_count ?? 1) > 1 ? <>
        {lessonDetails.isLoading ? <LoadingState /> : null}
        {lessonDetails.isError ? <Alert tone="error">Не удалось загрузить участников. <button type="button" onClick={() => { void lessonDetails.refetch(); }}>Повторить</button></Alert> : null}
        <LessonParticipants lesson={selectedCalendarLesson} isTeacher={isTeacher} canUpdate={selectedActions.canUpdateAttendance} pending={attendanceApplying !== null} onAttendance={(value, id) => { applyAttendance(selectedCalendarLesson, value, id); }} />
      </> : null}

      {/* US-08: attendance — доступна только для in_progress и completed (Teacher) */}
      {selectedActions.canUpdateAttendance && (selectedCalendarLesson.participant_count ?? 1) === 1 ? (
        <div className="selected-lesson-details__actions">
          <button
            className="button button--secondary"
            type="button"
            disabled={attendanceApplying !== null}
            onClick={() => { applyAttendance(selectedCalendarLesson, "present"); }}
          >
            Присутствовал
          </button>
          <button
            className="button button--secondary"
            type="button"
            disabled={attendanceApplying !== null}
            onClick={() => { applyAttendance(selectedCalendarLesson, "absent"); }}
          >
            Отсутствовал
          </button>
          <button className="button button--secondary" type="button" disabled={attendanceApplying !== null} onClick={() => { applyAttendance(selectedCalendarLesson, "not_set"); }}>Не отмечено</button>
        </div>
      ) : null}

      {/* Backend validates both actions; API status only controls their visibility. */}
      {selectedActions.canReschedule || selectedActions.canCancel ? (
        <div className="selected-lesson-details__actions">
          {selectedActions.canReschedule ? <button
            className="button button--secondary"
            type="button"
            onClick={() => { openReschedule(selectedCalendarLesson); }}
          >
            Перенести…
          </button> : null}
          {selectedActions.canCancel ? <button
            className="button button--secondary"
            type="button"
            onClick={() => { setCancelTarget(selectedCalendarLesson); setCancelReason(""); setCancelError(null); setSelectedCalendarLessonId(null); }}
          >
            Отменить занятие
          </button> : null}
        </div>
      ) : null}
      </div> : null}
    </Dialog>

    {/* ── Conflict drawer ─────────────────────────────────────────────── */}
    <Drawer
      open={Boolean(conflictDrawer)}
      eyebrow={conflictDrawer?.kind === "warning" ? "Конфликт расписания" : "Занятия"}
      title={conflictDrawer ? conflictDrawer.lessons.some((item) => item.type === "busy")
        ? intervalCountLabel(conflictDrawer.lessons.length)
        : conflictDrawer.kind === "warning" ? `${lessonCountLabel(conflictDrawer.lessons.filter((lesson) => scheduleItemStatus(lesson) !== "cancelled").length)} в одно время` : `${lessonCountLabel(conflictDrawer.lessons.length)} рядом` : "Наложение занятий"}
      description={conflictDrawer ? `${conflictDrawer.dateLabel} · ${stackTimeRange(conflictDrawer.lessons, timezone)}` : undefined}
      onClose={() => { setConflictDrawer(null); }}
    >
      {conflictDrawer?.kind === "warning" ? <div className="conflict-drawer__notice">
        <WarningIcon />
        <p>{conflictDrawer.lessons.some((item) => item.type === "busy")
          ? "Эти интервалы пересекаются по времени. Чужая занятость доступна только для просмотра."
          : "Эти занятия пересекаются по времени. Откройте нужное, чтобы проверить детали, перенести или отменить его."}</p>
      </div> : null}
      <ul className="conflict-drawer__list">
        {conflictDrawer?.lessons.map((lesson) => {
          if (lesson.type === "busy") return <li key={lesson.id}>
            <div className="conflict-drawer__lesson conflict-drawer__lesson--busy">
              <span className="conflict-drawer__time">{formatLessonTime(lesson.starts_at, lesson.duration_minutes, timezone)}</span>
              <span className="conflict-drawer__body"><strong>Занят</strong></span>
            </div>
          </li>;
          const status = lessonStatus(lesson);
          const cancelled = status === "cancelled";
          return <li key={lesson.id}>
            <button
              type="button"
              className={`conflict-drawer__lesson conflict-drawer__lesson--${subjectTone(lesson.title)}${cancelled ? " conflict-drawer__lesson--cancelled" : ""}`}
              onClick={() => {
                setConflictDrawer(null);
                setSelectedCalendarLessonId(lesson.id);
              }}
            >
              <span className="conflict-drawer__time">{formatLessonTime(lesson.starts_at, lesson.duration_minutes, timezone)}</span>
              <span className="conflict-drawer__body">
                <strong>{lesson.title}</strong>
                <span>{isTeacher ? (lesson.participant_count ?? 1) > 1 ? groupLabel(lesson) : `Ученик: ${personName(lesson.student)}` : `Преподаватель: ${personName(lesson.teacher)}${(lesson.participant_count ?? 1) > 1 ? " · Групповое занятие" : ""}`}</span>
              </span>
              <span className={`conflict-drawer__status conflict-drawer__status--${status}`}>{statusLabels[status]}</span>
              <span className="conflict-drawer__arrow" aria-hidden="true">→</span>
            </button>
          </li>;
        })}
      </ul>
    </Drawer>

    {/* ── Create lesson dialog ─────────────────────────────────────────── */}
    <Dialog open={createOpen} title="Создать занятие" variant="lesson" onClose={() => { if (!checkingConflicts) setCreateOpen(false); }}><LessonCreateForm students={students.data ?? []} studentsState={studentsState} onRetryStudents={() => { void students.refetch(); }} timezone={timezone} pending={checkingConflicts} serverError={conflictCheckError ?? undefined} serverTimeError={createTimeError ?? undefined} onTimeChange={() => { setCreateTimeError(null); }} onCancel={() => { setCreateOpen(false); }} onCreate={(payload) => { void requestCreate(payload); }} /></Dialog>

    {/* ── Single-lesson conflict dialog (US-04) ───────────────────────── */}
    <Dialog open={Boolean(conflictPayload)} title="Найдено пересечение" description="Проверьте расписание перед созданием занятия." onClose={() => { setConflictPayload(null); setConflicts([]); }}>
      <div className="conflict-warning-content">
        <p>Новое занятие пересекается с уже запланированным. Оно ещё не создано.</p>
        <div className="conflict-list" role="list" aria-label="Конфликтующие занятия">
          {conflicts.map((lesson) => <div className="conflict-item" role="listitem" key={lesson.id}><strong>{lesson.title}</strong><span>{formatConflictRange(lesson.starts_at, lesson.duration_minutes, timezone)}</span></div>)}
        </div>
        <div className="dialog__actions">
          <button className="button button--secondary" type="button" onClick={() => { setConflictPayload(null); setConflicts([]); }}>Изменить время</button>
          <button className="button button--primary" type="button" disabled={!conflictPayload || checkingConflicts} onClick={() => { if (!conflictPayload) return; void requestCreate(conflictPayload, true).finally(() => { setConflictPayload(null); setConflicts([]); }); }}>Создать несмотря на конфликт</button>
        </div>
      </div>
    </Dialog>

    {/* ── Series conflict dialog (US-09-15, US-09-16, US-09-17) ──────── */}
    <Dialog open={Boolean(seriesConflict)} title="Пересечения в серии" description="В серии обнаружены конфликты расписания." onClose={() => { if (!checkingConflicts) setSeriesConflict(null); }}>
      <div className="conflict-warning-content">
        <p>В серии занятий обнаружено {seriesConflict?.conflicts.length === 1 ? "пересечение" : "несколько пересечений"}. Серия ещё не создана.</p>
        <div className="conflict-list" role="list" aria-label="Конфликты серии">
          {seriesConflict?.conflicts.map((desc, i) => (
            <div className="conflict-item" role="listitem" key={i}><span>{desc}</span></div>
          ))}
        </div>
        <div className="dialog__actions">
          <button className="button button--secondary" type="button" onClick={() => { setSeriesConflict(null); }}>Изменить параметры</button>
          <button
            className="button button--primary"
            type="button"
            disabled={checkingConflicts}
            onClick={() => { if (seriesConflict) void requestCreate(seriesConflict.payload, true).finally(() => { setSeriesConflict(null); }); }}
          >
            Создать несмотря на конфликт
          </button>
        </div>
      </div>
    </Dialog>

    {/* ── Reschedule dialog (US-05) ────────────────────────────────────── */}
    <Dialog
      open={Boolean(rescheduleState && !rescheduleConflict)}
      title="Перенести занятие"
      description="Выберите новую дату и время. Остальные данные сохранятся."
      onClose={() => { if (!rescheduleApplying) { setRescheduleState(null); setRescheduleError(null); setRescheduleConflict(null); } }}
    >
      <div className="conflict-warning-content">
        <div className="form-field">
          <label htmlFor="reschedule-date">Новая дата</label>
          <LessonDateInput id="reschedule-date" value={rescheduleState?.date ?? ""}
            invalid={rescheduleSubmitted && Boolean(rescheduleFieldErrors.date)}
            errorId={rescheduleSubmitted && rescheduleFieldErrors.date ? "reschedule-date-error" : undefined}
            onChange={(value) => { setRescheduleError(null); setRescheduleConflict(null); setRescheduleState((state) => state ? { ...state, date: value } : state); }} />
          {rescheduleSubmitted && rescheduleFieldErrors.date ? <span id="reschedule-date-error" className="form-field__error" role="alert">{rescheduleFieldErrors.date}</span> : null}
        </div>
        <div className="form-field">
          <label htmlFor="reschedule-time">Новое время</label>
          <LessonTimePicker id="reschedule-time" value={rescheduleState?.time ?? ""}
            invalid={rescheduleSubmitted && Boolean(rescheduleFieldErrors.start)}
            errorId={rescheduleSubmitted && rescheduleFieldErrors.start ? "reschedule-time-error" : undefined}
            onChange={(value) => { setRescheduleError(null); setRescheduleConflict(null); setRescheduleState((state) => state ? { ...state, time: value } : state); }} />
          {rescheduleSubmitted && rescheduleFieldErrors.start ? <span id="reschedule-time-error" className="form-field__error" role="alert">{rescheduleFieldErrors.start}</span> : null}
        </div>
        {(rescheduleState?.lesson.participant_count ?? 1) > 1 ? <p>Занятие будет перенесено для всех участников.</p> : null}
        {rescheduleError ? <p className="form-field__error" role="alert">{rescheduleError}</p> : null}
        <div className="dialog__actions">
          <button className="button button--secondary" type="button" disabled={rescheduleApplying} onClick={() => { setRescheduleState(null); setRescheduleError(null); }}>Отмена</button>
          <button className="button button--primary" type="button" disabled={rescheduleApplying} onClick={() => { void applyReschedule(); }}>{rescheduleApplying ? "Сохраняем…" : "Сохранить перенос"}</button>
        </div>
      </div>
    </Dialog>

    <Dialog
      open={Boolean(rescheduleConflict)}
      title="Найдено пересечение"
      description="Проверьте расписание перед переносом занятия."
      onClose={() => { if (!rescheduleApplying) setRescheduleConflict(null); }}
    >
      <div className="conflict-warning-content">
        <p>Новое время пересекается с другими занятиями. Перенос ещё не выполнен.</p>
        <div className="conflict-list" role="list" aria-label="Конфликтующие занятия при переносе">
          {rescheduleConflict?.conflicts.map((lesson) => <div className="conflict-item" role="listitem" key={lesson.id}><strong>{lesson.title}</strong><span>{formatConflictRange(lesson.starts_at, lesson.duration_minutes, timezone)}</span></div>)}
        </div>
        <div className="dialog__actions">
          <button className="button button--secondary" type="button" disabled={rescheduleApplying} onClick={() => { setRescheduleConflict(null); }}>Изменить время</button>
          <button className="button button--primary" type="button" disabled={rescheduleApplying} onClick={() => { void applyReschedule(true); }}>{rescheduleApplying ? "Переносим…" : "Перенести несмотря на конфликт"}</button>
        </div>
      </div>
    </Dialog>

    {/* ── Cancel confirmation dialog (US-06) ──────────────────────────── */}
    <Dialog
      open={Boolean(cancelTarget)}
      title="Отменить занятие?"
      description={cancelTarget ? `«${cancelTarget.title}» — ${formatLessonDateTime(cancelTarget.starts_at, timezone)}` : ""}
      onClose={() => { if (!cancelApplying) { setCancelTarget(null); setCancelReason(""); setCancelError(null); } }}
    >
      <div className="conflict-warning-content">
        {(cancelTarget?.participant_count ?? 1) > 1 ? <p>Занятие будет отменено для всех участников.</p> : null}
        <p>Занятие будет отменено. Это действие нельзя будет отменить автоматически. Запись занятия сохранится.</p>
        {cancelError ? <Alert tone="error">{cancelError}</Alert> : null}
        <div className="form-field">
          <label htmlFor="cancel-reason">Причина отмены <span className="muted">(необязательно)</span></label>
          <textarea id="cancel-reason" className="input" rows={4} maxLength={500} value={cancelReason} disabled={cancelApplying} onChange={(event) => { setCancelReason(event.target.value); }} />
          <small className="form-field__hint">{cancelReason.length}/500</small>
        </div>
        <div className="dialog__actions">
          <button className="button button--secondary" type="button" disabled={cancelApplying} onClick={() => { setCancelTarget(null); setCancelReason(""); setCancelError(null); }}>Не отменять</button>
          <button className="button button--danger" type="button" disabled={cancelApplying} onClick={applyCancel}>{cancelApplying ? "Отменяем…" : "Да, отменить занятие"}</button>
        </div>
      </div>
    </Dialog>
  </>;
}

