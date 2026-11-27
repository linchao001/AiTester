import type { DeployStatus } from "../../api/client";

export const DEPLOY_STATUS_TEXT: Record<DeployStatus, string> = {
  running: "部署中",
  succeeded: "部署成功",
  failed: "部署失败",
};

export function formatDeployTime(ts: number): string {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
