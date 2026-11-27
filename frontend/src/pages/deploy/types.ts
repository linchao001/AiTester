export type EnvKind = "test" | "staging" | "prod";
export type EnvStatus = "ready" | "deploying" | "error" | "stopped";

export interface DeployEnv {
  id: string;
  name: string;
  kind: EnvKind;
  status: EnvStatus;
  host: string;
  version: string;
  devices: number;
  updated: string;
}

export type RunStatus = "passed" | "failed" | "running" | "queued";

export interface TestRun {
  id: string;
  env: string;
  suite: string;
  total: number;
  passed: number;
  failed: number;
  duration: string;
  started: string;
  status: RunStatus;
}
