import { useEffect, useRef, useState } from "react";
import type { TestProject, TestRunInfo } from "../../api/client";
import PageState from "../../components/PageState";
import { TEST_RUN_STATUS_TEXT, formatDeployTime, formatDuration, isSettled } from "./utils";

interface TestProjectDetailProps {
  project: TestProject;
  runs: TestRunInfo[];
  runsAvailable: boolean;
  auxWarning: string;
  defaultDeviceLabel: string;
  refreshing: boolean;
  onBack: () => void;
  onEdit: () => void;
  onRun: () => void;
  onRefresh: () => void;
  onOpenLog: (run: TestRunInfo) => void;
  onOpenReport: (run: TestRunInfo) => void;
  onStop: (run: TestRunInfo) => void;
  onRerunFailed: (run: TestRunInfo) => void;
  onDeleteRun: (run: TestRunInfo) => Promise<boolean>;
  onDeleteRuns: (runIds: string[]) => Promise<boolean>;
}

export default function TestProjectDetail({
  project, runs, runsAvailable, auxWarning, defaultDeviceLabel,
  refreshing, onBack, onEdit, onRun, onRefresh, onOpenLog, onOpenReport,
  onStop, onRerunFailed, onDeleteRun, onDeleteRuns,
}: TestProjectDetailProps) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const selectAllRef = useRef<HTMLInputElement>(null);

  const pageCount = Math.max(1, Math.ceil(runs.length / pageSize));
  const currentPage = Math.min(Math.max(1, page), pageCount);
  const pageRuns = runs.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize,
  );
  const pageSelectable = pageRuns.filter((r) => isSettled(r.status));
  const pageSelectedCount = pageSelectable.filter(
    (r) => selected.has(r.run_id),
  ).length;
  const allPageSelected =
    pageSelectable.length > 0 && pageSelectedCount === pageSelectable.length;

  useEffect(() => {
    setSelected(new Set());
    setPage(1);
    setPageSize(10);
  }, [project.id]);

  useEffect(() => {
    setPage((prev) => Math.min(Math.max(1, prev), pageCount));
  }, [pageCount]);

  useEffect(() => {
    setSelected((prev) => {
      const valid = new Set(
        runs.filter((r) => isSettled(r.status)).map((r) => r.run_id)
      );
      let changed = false;
      const next = new Set<string>();
      prev.forEach((id) => {
        if (valid.has(id)) next.add(id);
        else changed = true;
      });
      return changed ? next : prev;
    });
  }, [runs]);

  useEffect(() => {
    const el = selectAllRef.current;
    if (el) {
      el.indeterminate =
        pageSelectedCount > 0 && pageSelectedCount < pageSelectable.length;
    }
  }, [pageSelectedCount, pageSelectable.length]);

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function toggleAll() {
    setSelected((prev) => {
      const next = new Set(prev);
      pageSelectable.forEach((r) => {
        if (allPageSelected) next.delete(r.run_id);
        else next.add(r.run_id);
      });
      return next;
    });
  }

  async function deleteSelected() {
    if (selected.size === 0) return;
    const ok = await onDeleteRuns([...selected]);
    if (ok) setSelected(new Set());
  }

  const total = runs.length;
  const running = runs.filter((r) => r.status === "running").length;
  const pending = runs.filter((r) => r.status === "pending").length;
  const latest = runs.reduce<TestRunInfo | null>(
    (acc, r) => (acc === null || r.started_at > acc.started_at ? r : acc),
    null,
  );
  // 用例统计取最近一次包含 JUnit 数据的执行：多次执行不累加，避免同一批用例重复计数
  const caseRun = runs
    .filter((r) => r.total_cases > 0)
    .reduce<TestRunInfo | null>(
      (acc, r) => (acc === null || r.started_at > acc.started_at ? r : acc),
      null,
    );
  const totalCases = caseRun?.total_cases ?? 0;
  const passedCases = caseRun?.passed_cases ?? 0;
  const failedCases = caseRun?.failed_cases ?? 0;
  const skippedCases = caseRun?.skipped_cases ?? 0;
  const caseKnown = caseRun !== null;
  const caseFinished = passedCases + failedCases;
  const casePassRate = caseFinished === 0
    ? "—"
    : `${Math.round((passedCases / caseFinished) * 100)}%`;
  const durations = runs
    .filter((r) => r.finished_at !== null)
    .map((r) => Math.max(0, (r.finished_at as number) - r.started_at));
  const avgDuration = durations.length === 0
    ? "—"
    : formatDuration(durations.reduce((sum, d) => sum + d, 0) / durations.length);

  return (
    <>
      <div className="dep-toolbar">
        <button className="mini-btn" onClick={onBack}>← 返回项目列表</button>
        {auxWarning && <span className="dep-count">· {auxWarning}</span>}
        <div className="spacer" />
        <button className="mini-btn" disabled={refreshing} onClick={onRefresh}>
          {refreshing ? "刷新中…" : "↻ 刷新"}
        </button>
        <button className="mini-btn" onClick={onEdit}>编辑项目</button>
        <button
          className="btn-primary"
          onClick={onRun}
        >
          ▶ 执行
        </button>
      </div>

      <div className="dep-detail">
        <div className="dep-card-head">
          <span className="dep-card-name">🧪 {project.name}</span>
          {latest ? (
            <span className={`dep-badge ${latest.status}`}>
              {TEST_RUN_STATUS_TEXT[latest.status]}
            </span>
          ) : (
            <span className="dep-badge undeployed">未执行</span>
          )}
        </div>
        <div className="dep-card-kind">{project.desc || "暂无描述"}</div>
        <div className="dep-detail-row">
          <span className="dep-detail-k">git 仓库</span>
          <span className="dep-pkg" title={project.repo_ssh}>{project.repo_ssh}</span>
        </div>
        <div className="dep-detail-row">
          <span className="dep-detail-k">默认设备</span>
          <span>{defaultDeviceLabel}</span>
        </div>
        {project.workdir && (
          <div className="dep-detail-row">
            <span className="dep-detail-k">执行目录</span>
            <span className="dep-pkg" title={project.workdir}>{project.workdir}</span>
          </div>
        )}
        {project.command && (
          <div className="dep-detail-row">
            <span className="dep-detail-k">默认指令</span>
            <span className="dep-pkg" title={project.command}>{project.command}</span>
          </div>
        )}
        {project.report_entry && (
          <div className="dep-detail-row">
            <span className="dep-detail-k">报告入口</span>
            <span className="dep-pkg" title={project.report_entry}>{project.report_entry}</span>
          </div>
        )}
      </div>

      <div className="dep-stats">
        <div className="dep-stat">
          <span className="k">执行批次</span>
          <span className="v">{runsAvailable ? total : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">用例总数</span>
          <span className="v">{runsAvailable && caseKnown ? totalCases : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">用例通过</span>
          <span className="v ok">{runsAvailable && caseKnown ? passedCases : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">用例失败</span>
          <span className="v fail">{runsAvailable && caseKnown ? failedCases : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">用例跳过</span>
          <span className="v">{runsAvailable && caseKnown ? skippedCases : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">进行中</span>
          <span className="v">{runsAvailable ? running : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">未开始</span>
          <span className="v">{runsAvailable ? pending : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">用例通过率</span>
          <span className="v">{runsAvailable && caseKnown ? casePassRate : "—"}</span>
        </div>
        <div className="dep-stat">
          <span className="k">平均耗时</span>
          <span className="v">{runsAvailable ? avgDuration : "—"}</span>
        </div>
      </div>
      <div className="dep-note">
        用例统计取最近一次包含 JUnit 数据的执行，多次执行不累加；执行批次与平均耗时按历史记录汇总。
      </div>

      <div className="dep-toolbar">
        <span className="dep-count">执行记录</span>
        {runsAvailable && <span className="dep-count">· 共 {total} 条</span>}
        <div className="spacer" />
        {selected.size > 0 && (
          <>
            <span className="dep-count">已选 {selected.size} 条</span>
            <button className="mini-btn danger" onClick={() => void deleteSelected()}>
              批量删除
            </button>
          </>
        )}
      </div>

      {!runsAvailable ? (
        <PageState
          icon="⚠️"
          title="执行记录暂时无法加载"
          desc="可稍后点击右上角「刷新」重试。"
        />
      ) : runs.length === 0 ? (
        <PageState
          icon="📄"
          title="还没有执行记录"
          desc="执行完成后，批次结果会在这里按时间展示。"
        />
      ) : (
        <>
        <div className="p-table dep-table-full">
          <table>
            <thead>
              <tr>
                <th style={{ width: 36 }}>
                  <input
                    ref={selectAllRef}
                    type="checkbox"
                    checked={allPageSelected}
                    disabled={pageSelectable.length === 0}
                    title="全选当前页可删除的执行记录"
                    onChange={toggleAll}
                  />
                </th>
                <th style={{ width: 140 }}>开始时间</th>
                <th style={{ width: 110 }}>设备</th>
                <th style={{ width: 64 }}>方式</th>
                <th>执行指令</th>
                <th style={{ width: 70 }}>用例</th>
                <th style={{ width: 84 }}>结果</th>
                <th style={{ width: 76 }}>退出码</th>
                <th style={{ width: 84 }}>耗时</th>
                <th style={{ width: 250 }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {pageRuns.map((r) => (
                <tr key={r.run_id}>
                  <td>
                    <input
                      type="checkbox"
                      checked={selected.has(r.run_id)}
                      disabled={!isSettled(r.status)}
                      title={!isSettled(r.status)
                        ? "未结束的任务不能删除，请先停止"
                        : "选择"}
                      onChange={() => toggle(r.run_id)}
                    />
                  </td>
                  <td className="dep-muted">{formatDeployTime(r.started_at)}</td>
                  <td title={r.host || undefined}>{r.device_name || r.host || "—"}</td>
                  <td className="dep-muted">{r.mode === "custom" ? "自定义" : "直接"}</td>
                  <td>
                    <span className="dep-pkg" title={r.command}>{r.command || "—"}</span>
                  </td>
                  <td className="dep-muted">
                    {r.total_cases > 0 ? `${r.passed_cases}/${r.total_cases}` : "—"}
                  </td>
                  <td>
                    <span className={`dep-badge ${r.status}`}>
                      {TEST_RUN_STATUS_TEXT[r.status]}
                    </span>
                  </td>
                  <td className="dep-muted">{r.exit_code ?? "—"}</td>
                  <td className="dep-muted">
                    {r.finished_at === null
                      ? "—"
                      : formatDuration(Math.max(0, r.finished_at - r.started_at))}
                  </td>
                  <td>
                    <div className="row-acts">
                      {!isSettled(r.status) && (
                        <button className="mini-btn danger" onClick={() => onStop(r)}>停止</button>
                      )}
                      <button className="mini-btn" onClick={() => onOpenLog(r)}>日志</button>
                      {r.report_path && (
                        <button className="mini-btn" onClick={() => onOpenReport(r)}>报告</button>
                      )}
                      {project.rerun_failed && isSettled(r.status) && r.report_path && (
                        <button
                          className="mini-btn"
                          title="按该次报告新增一条执行，只跑报告中的失败用例"
                          onClick={() => onRerunFailed(r)}
                        >
                          重跑失败用例
                        </button>
                      )}
                      {isSettled(r.status) && (
                        <button className="mini-btn danger" onClick={() => void onDeleteRun(r)}>
                          删除
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="dep-pager">
          <span>
            每页
            <select
              value={pageSize}
              onChange={(e) => {
                setPageSize(Number(e.target.value));
                setPage(1);
              }}
            >
              {[10, 20, 50].map((n) => (
                <option key={n} value={n}>{n}</option>
              ))}
            </select>
            条
          </span>
          <div className="spacer" />
          <button className="mini-btn" disabled={currentPage <= 1}
            onClick={() => setPage(1)}>« 首页</button>
          <button className="mini-btn" disabled={currentPage <= 1}
            onClick={() => setPage(currentPage - 1)}>‹ 上一页</button>
          <span className="dep-count">第 {currentPage} / {pageCount} 页</span>
          <button className="mini-btn" disabled={currentPage >= pageCount}
            onClick={() => setPage(currentPage + 1)}>下一页 ›</button>
          <button className="mini-btn" disabled={currentPage >= pageCount}
            onClick={() => setPage(pageCount)}>末页 »</button>
        </div>
        </>
      )}

      <p className="dep-tip">
        执行记录与日志持久化在本地，刷新页面或重启服务后仍可回看；执行中的数据会持续刷新。
      </p>
    </>
  );
}
