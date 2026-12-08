import { ServerRun } from "./types";
export function shanghaiDate(iso: string): string {
  const date = new Date(Date.parse(iso) + 8 * 3600_000);
  return Number.isNaN(date.getTime()) ? "时间未知" : date.toISOString().slice(0, 16).replace("T", " ");
}
export function currentMonth(): string { return shanghaiDate(new Date().toISOString()).slice(0, 7); }
const reasons: Record<string, string> = {
  location_gap: "定位中断", endpoint_gap: "起终点记录不完整", poor_accuracy: "定位精度不足",
  implausible_jump: "异常跳点", non_monotonic_time: "采样时间异常", no_effective_distance: "没有可确认的运动距离",
  lap_order_violation: "检查点顺序异常", outside_time_bounds: "采样时间超出范围", isolated_jump_removed: "已剔除孤立跳点",
};
export function reasonText(values: string[]): string { return values.map(v => reasons[v] || v).join("、"); }
export function recordStatus(run: ServerRun): string {
  if (run.state !== "completed") return ({ running: "记录中", paused: "已暂停", awaiting_upload: "等待补传", abandoned: "已放弃" } as Record<string, string>)[run.state] || "等待处理";
  if (run.validity?.status === "invalid") return "异常";
  return run.validity?.status === "valid" ? "有效" : "待判定";
}
