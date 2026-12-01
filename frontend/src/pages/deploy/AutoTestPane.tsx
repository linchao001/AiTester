import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  deleteTestProject,
  deleteTestRun,
  deleteTestRuns,
  getDevices,
  getTestProjects,
  getTestRuns,
  postTestRun,
  rerunTestRunFailed,
  stopTestRun,
  type Device,
  type TestProject,
  type TestRunInfo,
} from "../../api/client";
import PageState from "../../components/PageState";
import TestProjectDetail from "./TestProjectDetail";
import TestProjectFormModal from "./TestProjectFormModal";
import TestRunDialog, { type TestRunPayload } from "./TestRunDialog";
import TestRunLogDialog from "./TestRunLogDialog";
import TestRunReportDialog from "./TestRunReportDialog";
import { TEST_RUN_STATUS_TEXT, formatDeployTime } from "./utils";

export default function AutoTestPane() {
  const [projects, setProjects] = useState<TestProject[]>([]);
  const [devices, setDevices] = useState<Device[]>([]);
  const [runs, setRuns] = useState<TestRunInfo[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [modal, setModal] = useState<{ mode: "create" | "edit"; project: TestProject | null } | null>(null);
  const [runTarget, setRunTarget] = useState<TestProject | null>(null);
  const [logTarget, setLogTarget] = useState<{ project: TestProject; run: TestRunInfo } | null>(null);
  const [reportTarget, setReportTarget] = useState<{ project: TestProject; run: TestRunInfo } | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [auxWarning, setAuxWarning] = useState("");
  const [devicesAvailable, setDevicesAvailable] = useState(true);
  const [runsAvailable, setRunsAvailable] = useState(true);
  const [toastMsg, setToastMsg] = useState("");
  const toastTimer = useRef<number>();

  const toast = useCallback((msg: string) => {
    setToastMsg(msg);
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToastMsg(""), 2200);
  }, []);

  const reloadRuns = useCallback(async () => {
    try {
      const res = await getTestRuns();
      setRuns(res.runs);
      setRunsAvailable(true);
    } catch {
      // 列表刷新失败不覆盖整页错误；下一次轮询会重试
    }
  }, []);

  const reload = useCallback(async () => {
    setRefreshing(true);
    try {
      // 项目列表是主数据；设备与执行记录只是附属信息，单独失败不能把空项目列表
      // 打成「加载失败」——降级展示并在工具栏提示即可。
      const [pjRes, devRes, runRes] = await Promise.allSettled([
        getTestProjects(), getDevices(), getTestRuns(),
      ]);
      if (pjRes.status === "fulfilled") {
        setProjects(pjRes.value.projects);
        setError("");
      } else {
        setError(pjRes.reason instanceof Error ? pjRes.reason.message : String(pjRes.reason));
      }
      if (devRes.status === "fulfilled") {
        setDevices(devRes.value.devices);
        setDevicesAvailable(true);
      } else {
        setDevicesAvailable(false);
      }
      if (runRes.status === "fulfilled") {
        setRuns(runRes.value.runs);
        setRunsAvailable(true);
      } else {
        setRunsAvailable(false);
      }
      const failed: string[] = [];
      if (devRes.status === "rejected") failed.push("设备状态");
      if (runRes.status === "rejected") failed.push("执行记录");
      setAuxWarning(
        failed.length ? `${failed.join("、")}暂时无法加载，可稍后刷新重试` : ""
      );
    } finally {
      setRefreshing(false);
      setLoaded(true);
    }
  }, []);

  useEffect(() => { void reload(); }, [reload]);
  useEffect(() => () => { window.clearTimeout(toastTimer.current); }, []);

  const connected = useMemo(() => devices.filter((d) => d.connected), [devices]);
  const deviceOptions = useMemo(
    () => devices.map((d) => ({
      id: d.id, name: d.name, connected: d.connected, addr: d.addr, kind: d.kind,
    })),
    [devices],
  );
  const hasRunning = runs.some((r) => r.status === "running" || r.status === "pending");

  useEffect(() => {
    if (!hasRunning) return;
    const id = window.setInterval(() => { void reloadRuns(); }, 2000);
    return () => window.clearInterval(id);
  }, [hasRunning, reloadRuns]);

  /** 每个项目取最近一次执行与累计统计：卡片展示「最近结果 + 累计/通过率」。 */
  const latestByProject = useMemo(() => {
    const map: Record<string, TestRunInfo> = {};
    for (const run of runs) {
      const current = map[run.project_id];
      if (!current || run.started_at > current.started_at) map[run.project_id] = run;
    }
    return map;
  }, [runs]);

  const statsByProject = useMemo(() => {
    const map: Record<string, { total: number }> = {};
    for (const run of runs) {
      const stats = map[run.project_id]
        ?? (map[run.project_id] = { total: 0 });
      stats.total += 1;
    }
    return map;
  }, [runs]);

  /** 每个项目最近一次带 JUnit 数据的执行，用于卡片展示用例结果。 */
  const latestCaseByProject = useMemo(() => {
    const map: Record<string, TestRunInfo> = {};
    for (const run of runs) {
      if (run.total_cases <= 0) continue;
      const current = map[run.project_id];
      if (!current || run.started_at > current.started_at) map[run.project_id] = run;
    }
    return map;
  }, [runs]);

  const selectedProject = useMemo(
    () => projects.find((p) => p.id === selectedId) ?? null,
    [projects, selectedId],
  );
  const projectRuns = useMemo(
    () => (selectedProject ? runs.filter((r) => r.project_id === selectedProject.id) : []),
    [runs, selectedProject],
  );

  function defaultDeviceLabel(project: TestProject): string {
    if (!project.default_device_id) return "未关联设备";
    const device = devices.find((d) => d.id === project.default_device_id);
    if (device) return `${device.name}${device.connected ? "" : "（未连接）"}`;
    return devicesAvailable ? "设备已失效" : "—";
  }

  async function onRemove(project: TestProject) {
    if (!window.confirm(
      `删除测试项目「${project.name}」？已产生的执行记录会保留，删除后不可恢复。`
    )) return;
    try {
      await deleteTestProject(project.id);
      toast(`已删除项目「${project.name}」`);
      await reload();
    } catch (err) {
      toast(err instanceof ApiError ? err.message : String(err));
    }
  }

  /** 启动真实执行：后端先准备/更新仓库与执行环境，再在本机跑指令。 */
  async function startRun(payload: TestRunPayload) {
    if (!runTarget) return;
    const run = await postTestRun({
      project_id: runTarget.id,
      device_id: payload.mode === "direct" ? payload.deviceId : "",
      command: payload.command,
      mode: payload.mode,
    });
    setRuns((prev) => [run, ...prev]);
    setLogTarget({ project: runTarget, run });
  }

  async function stopRun(run: TestRunInfo) {
    try {
      await stopTestRun(run.run_id);
      toast("已请求停止执行");
      await reloadRuns();
    } catch (err) {
      toast(err instanceof ApiError ? err.message : String(err));
    }
  }

  /** 按报告重跑失败用例：新增一条记录，直接打开日志看进度。 */
  async function rerunFailed(project: TestProject, run: TestRunInfo) {
    try {
      const created = await rerunTestRunFailed(run.run_id);
      setRuns((prev) => [created, ...prev]);
      toast("已提交重跑，仅执行报告中的失败用例");
      setLogTarget({ project, run: created });
    } catch (err) {
      toast(err instanceof ApiError ? err.message : String(err));
    }
  }

  async function deleteRun(run: TestRunInfo): Promise<boolean> {
    if (!window.confirm(
      `删除执行记录「${run.run_id}」？日志会一并删除，删除后不可恢复。`
    )) return false;
    try {
      await deleteTestRun(run.run_id);
      if (logTarget?.run.run_id === run.run_id) setLogTarget(null);
      if (reportTarget?.run.run_id === run.run_id) setReportTarget(null);
      toast("已删除执行记录");
      await reloadRuns();
      return true;
    } catch (err) {
      toast(err instanceof ApiError ? err.message : String(err));
      return false;
    }
  }

  async function deleteRuns(runIds: string[]): Promise<boolean> {
    if (runIds.length === 0) return false;
    if (!window.confirm(
      `删除选中的 ${runIds.length} 条执行记录？日志会一并删除，删除后不可恢复。`
    )) return false;
    try {
      const res = await deleteTestRuns(runIds);
      if (logTarget && runIds.includes(logTarget.run.run_id)) setLogTarget(null);
      if (reportTarget && runIds.includes(reportTarget.run.run_id)) setReportTarget(null);
      const skipped = res.skipped_unsettled > 0
        ? `，${res.skipped_unsettled} 条未结束的记录未删除`
        : "";
      toast(`已删除 ${res.deleted} 条执行记录${skipped}`);
      await reloadRuns();
      return true;
    } catch (err) {
      toast(err instanceof ApiError ? err.message : String(err));
      return false;
    }
  }

  return (
    <div className="dep-body">
      {selectedProject ? (
        <TestProjectDetail
          project={selectedProject}
          runs={projectRuns}
          runsAvailable={runsAvailable}
          auxWarning={auxWarning}
          defaultDeviceLabel={defaultDeviceLabel(selectedProject)}
          refreshing={refreshing}
          onBack={() => setSelectedId(null)}
          onEdit={() => setModal({ mode: "edit", project: selectedProject })}
          onRun={() => setRunTarget(selectedProject)}
          onRefresh={() => void reload()}
          onOpenLog={(run) => setLogTarget({ project: selectedProject, run })}
          onOpenReport={(run) => setReportTarget({ project: selectedProject, run })}
          onStop={(run) => void stopRun(run)}
          onRerunFailed={(run) => void rerunFailed(selectedProject, run)}
          onDeleteRun={deleteRun}
          onDeleteRuns={deleteRuns}
        />
      ) : (
        <>
          <div className="dep-toolbar">
            <span className="dep-count">共 {projects.length} 个项目</span>
            {devicesAvailable && (
              <span className="dep-count">· 已连接 {connected.length} 台设备</span>
            )}
            {auxWarning && <span className="dep-count">· {auxWarning}</span>}
            <div className="spacer" />
            <button className="mini-btn" disabled={refreshing} onClick={() => void reload()}>
              {refreshing ? "刷新中…" : "↻ 刷新"}
            </button>
            <button
              className="btn-primary"
              onClick={() => setModal({ mode: "create", project: null })}
            >
              ＋ 新建项目
            </button>
          </div>

          {error && (
            <PageState
              icon="⚠️"
              title="测试项目加载失败"
              desc={error}
              actions={<button className="btn-primary" onClick={() => void reload()}>↻ 重试</button>}
            />
          )}
          {loaded && !error && projects.length === 0 && (
            <PageState
              icon="🧪"
              title="还没有测试项目"
              desc="登记一个 git 仓库并关联默认设备，就能在这里管理自动化测试项目并查看执行记录与统计。"
              actions={
                <button className="btn-primary" onClick={() => setModal({ mode: "create", project: null })}>
                  ＋ 新建项目
                </button>
              }
            />
          )}
          {!error && projects.length > 0 && (
            <div className="dep-grid">
              {projects.map((p) => {
                const latest = latestByProject[p.id];
                const latestCase = latestCaseByProject[p.id];
                const stats = statsByProject[p.id];
                const summary = !runsAvailable
                  ? "—"
                  : latestCase
                    ? `最近 ${latestCase.passed_cases}/${latestCase.total_cases} 通过`
                    : stats && stats.total > 0
                      ? `累计 ${stats.total} 次`
                      : "暂无记录";
                return (
                  <div
                    key={p.id}
                    className="dep-card clickable"
                    onClick={() => setSelectedId(p.id)}
                  >
                    <div className="dep-card-head">
                      <span className="dep-card-name" title={p.name}>🧪 {p.name}</span>
                      {latest ? (
                        <span className={`dep-badge ${latest.status}`}>
                          {TEST_RUN_STATUS_TEXT[latest.status]}
                        </span>
                      ) : runsAvailable ? (
                        <span className="dep-badge undeployed">未执行</span>
                      ) : (
                        <span className="dep-muted card-tail">—</span>
                      )}
                    </div>
                    <div className="dep-card-kind">{p.desc || "暂无描述"}</div>
                    <dl className="dep-kv">
                      <dt>仓库</dt>
                      <dd title={p.repo_ssh}>{p.repo_ssh}</dd>
                      <dt>设备</dt>
                      <dd>{defaultDeviceLabel(p)}</dd>
                      <dt>执行</dt>
                      <dd>{summary}</dd>
                    </dl>
                    {latest && (
                      <div className="dep-muted">最近执行 {formatDeployTime(latest.started_at)}</div>
                    )}
                    <div className="dep-card-acts">
                      <button
                        className="mini-btn"
                        onClick={(e) => { e.stopPropagation(); setSelectedId(p.id); }}
                      >
                        详情
                      </button>
                      <button
                        className="mini-btn"
                        onClick={(e) => { e.stopPropagation(); setRunTarget(p); }}
                      >
                        执行
                      </button>
                      <button
                        className="mini-btn"
                        onClick={(e) => {
                          e.stopPropagation();
                          setModal({ mode: "edit", project: p });
                        }}
                      >
                        编辑
                      </button>
                      <button
                        className="mini-btn danger"
                        onClick={(e) => { e.stopPropagation(); void onRemove(p); }}
                      >
                        删除
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <p className="dep-tip">
            项目登记 git 仓库的 SSH 链接与默认关联设备，创建时不克隆仓库；执行档案可配置
            工作目录、默认指令、依赖安装、环境变量、超时与报告入口，留空按 ZFrame 默认行为执行。
            执行时默认使用关联设备，可在执行弹窗里临时更换；点击项目卡片可查看执行记录与统计。
          </p>
        </>
      )}

      {modal && (
        <TestProjectFormModal
          mode={modal.mode}
          project={modal.project}
          deviceOptions={deviceOptions}
          onClose={() => setModal(null)}
          onSaved={(msg) => { toast(msg); void reload(); }}
        />
      )}
      {runTarget && (
        <TestRunDialog
          project={runTarget}
          devices={deviceOptions}
          onClose={() => setRunTarget(null)}
          onStart={startRun}
        />
      )}
      {logTarget && (
        <TestRunLogDialog
          project={logTarget.project}
          run={logTarget.run}
          onClose={() => setLogTarget(null)}
          onOpenReport={() => setReportTarget({
            project: logTarget.project,
            run: logTarget.run,
          })}
          onStop={() => void stopRun(logTarget.run)}
        />
      )}
      {reportTarget && (
        <TestRunReportDialog
          project={reportTarget.project}
          run={reportTarget.run}
          onClose={() => setReportTarget(null)}
        />
      )}
      {toastMsg && <div className="toast show">{toastMsg}</div>}
    </div>
  );
}
