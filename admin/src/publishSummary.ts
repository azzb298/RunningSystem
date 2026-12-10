// Human-readable prepublish summary: rules + applicable objects (A03).
export type SummaryScope = {
  audience: string;
  course_ids: string[];
  starts_on: string;
  ends_on: string;
};
export type SummaryCourse = { id: string; school_id: string; name: string; class_name: string };

const value = (rules: Record<string, unknown>, key: string) => rules[key];

export function publishSummary(
  planName: string,
  expectedVersion: number,
  rules: Record<string, unknown>,
  scope: SummaryScope,
  courses: SummaryCourse[],
): string {
  const audience =
    scope.audience === "courses"
      ? scope.course_ids
          .map((id) => {
            const c = courses.find((x) => x.id === id);
            return c ? `${c.name}（${c.class_name || "未分班"}）` : id;
          })
          .join("、") || "（未选择课程）"
      : "全校学生";
  const dates = `${scope.starts_on || "未设置"} 至 ${scope.ends_on || "未设置"}（含当天，北京时间）`;
  const targetRuns = value(rules, "target_runs");
  const targetDistance = value(rules, "target_distance_m");
  const minDistance = value(rules, "min_distance_m");
  const minLaps = value(rules, "min_laps");
  return [
    `任务：${planName || "（未命名）"}（基于 v${expectedVersion}）`,
    `适用对象：${audience}`,
    `有效期：${dates}`,
    `目标次数：${targetRuns ?? "—"}`,
    `目标里程：${targetDistance == null ? "—" : targetDistance + " 米"}`,
    `单次最低里程：${minDistance == null ? "—" : minDistance + " 米"}`,
    `单次最低圈数：${minLaps ?? "—"}`,
    "确认后将发布新的不可变版本；原版本与已开始运动的快照保留，不会原地改写。",
  ].join("\n");
}
