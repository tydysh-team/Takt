// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import type { ProgressMetricComparison } from "../../api/types";
import { MetricComparison } from "./MetricComparison";

afterEach(cleanup);

it.each([
  { current: 90, previous: 70, delta: 20, state: "changed", expected: "Рост +20 п. п." },
  { current: 70, previous: 90, delta: -20, state: "changed", expected: "Снижение -20 п. п." },
  { current: 0, previous: 0, delta: 0, state: "unchanged", expected: "Без изменений" },
  { current: 0, previous: null, delta: null, state: "no_baseline", expected: "Недостаточно данных для сравнения" },
  { current: null, previous: 0, delta: null, state: "no_current", expected: "Нет данных за период" },
] as const)("shows $expected from the API state", ({ expected, ...metric }) => {
  const withUnit: ProgressMetricComparison = { ...metric, unit: "percentage_points" };
  render(<MetricComparison label="Посещаемость" metric={withUnit} />);
  expect(screen.getByText((content) => content.endsWith(expected))).toBeTruthy();
});
