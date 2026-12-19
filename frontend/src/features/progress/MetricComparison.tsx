import type { ProgressMetricComparison } from "../../api/types";

const valueFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const deltaFormat = new Intl.NumberFormat("ru-RU", { signDisplay: "always", maximumFractionDigits: 2 });
const units = {
  percentage_points: "п. п.",
  grade_points: "балл.",
  assignments: "шт.",
} as const;

export function MetricComparison({ label, metric }: { label: string; metric: ProgressMetricComparison }) {
  const formatValue = (value: number | null) => value === null
    ? "Нет данных"
    : valueFormat.format(value) + (metric.unit === "percentage_points" ? "%" : "");
  let result: string;
  switch (metric.state) {
    case "no_current":
      result = "Нет данных за период";
      break;
    case "no_baseline":
      result = "Недостаточно данных для сравнения";
      break;
    case "unchanged":
      result = "Без изменений";
      break;
    case "changed":
      result = metric.delta === null ? "Недостаточно данных для сравнения"
        : `${metric.delta > 0 ? "Рост" : "Снижение"} ${deltaFormat.format(metric.delta)} ${units[metric.unit]}`;
      break;
  }
  return <p className="progress-period__label">
    <strong>{label}</strong>{" · Сейчас "}{formatValue(metric.current)}{", ранее "}{formatValue(metric.previous)}{" · "}{result}
  </p>;
}
