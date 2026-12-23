import type { ReactNode } from "react";

import type { ProgressResponse } from "../../api/types";
import { AttendanceBlock } from "./AttendanceBlock";
import { HomeworkBlock } from "./HomeworkBlock";
import { MetricComparison } from "./MetricComparison";
import { formatPeriodLabel } from "./progress-format";
import { ReviewsBlock } from "./ReviewsBlock";

export function ProgressReport({
  data,
  attendanceAction,
  homeworkAction,
  reviewsAction,
}: {
  data: ProgressResponse;
  attendanceAction?: ReactNode;
  homeworkAction?: ReactNode;
  reviewsAction?: ReactNode;
}) {
  const comparison = data.comparison;
  const previous = comparison?.previous_period;
  return (
    <div className="progress-report">
      {comparison ? (
        <p className="progress-period__label">
          {previous
            ? `Сравнение с периодом ${formatPeriodLabel(previous, comparison.timezone)} · ${comparison.timezone}`
            : "Сравнение доступно для полных календарных дней."}
        </p>
      ) : null}
      <AttendanceBlock data={data.attendance} action={attendanceAction} comparison={comparison && previous
        ? <MetricComparison label="Посещаемость" metric={comparison.attendance_rate} /> : null}
      />
      <HomeworkBlock data={data.homework} action={homeworkAction} comparison={comparison && previous ? <>
        <MetricComparison label="Отправлено" metric={comparison.submitted} />
        <MetricComparison label="Выполнение" metric={comparison.completion_rate} />
      </> : null}
      />
      <ReviewsBlock data={data.reviews} action={reviewsAction} comparison={comparison && previous
        ? <MetricComparison label="Средняя оценка" metric={comparison.average_grade} /> : null}
      />
    </div>
  );
}
