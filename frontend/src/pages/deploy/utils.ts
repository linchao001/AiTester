import type { DeployStatus, TestRunStatus } from "../../api/client";

export const DEPLOY_STATUS_TEXT: Record<DeployStatus, string> = {
  running: "部署中",
  succeeded: "部署成功",
  failed: "部署失败",
};

export const TEST_RUN_STATUS_TEXT: Record<TestRunStatus, string> = {
  pending: "未开始",
  running: "进行中",
  finished: "已完成",
  terminated: "被终止",
};

/** 未开始/进行中都算没结束：不能删除，只能等结束或先停止。 */
export function isSettled(status: TestRunStatus): boolean {
  return status === "finished" || status === "terminated";
}

export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export function formatDeployTime(ts: number): string {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
