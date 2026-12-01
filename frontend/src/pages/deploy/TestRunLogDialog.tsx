import { useEffect, useState } from "react";
import {
  getTestRunLog,
  type TestProject,
  type TestRunInfo,
  type TestRunStatus,
} from "../../api/client";
import { useLogStream, useStickToBottom } from "./logStream";
import { TEST_RUN_STATUS_TEXT } from "./utils";

interface TestRunLogDialogProps {
  project: TestProject;
  run: TestRunInfo;
  onClose: () => void;
  onOpenReport?: () => void;
  onStop?: () => void;
}

export default function TestRunLogDialog({
  project, run, onClose, onOpenReport, onStop,
}: TestRunLogDialogProps) {
  /* 日志只渲染尾窗：pytest 全量输出可达数十万行，全文拼进 DOM 就是本页 ANR 的来源。
     增量拉取、窗口截断与串行轮询都在 useLogStream 里，这里只管展示。 */
  const [exitCode, setExitCode] = useState<number | null>(run.exit_code);
  const [reportPath, setReportPath] = useState(run.report_path);

  const { view: log, status, error, truncated } = useLogStream({
    id: run.run_id,
    fetchLog: (offset) => getTestRunLog(run.run_id, offset),
    isActive: (s) => s === "running" || s === "pending",
    onResponse: (res) => {
      setExitCode(res.exit_code);
      setReportPath(res.report_path);
    },
  });
  const { preRef, stick, onScroll, jumpToLatest } = useStickToBottom(log);

  useEffect(() => {
    function onKey(e: KeyboardEvent) { if (e.key === "Escape") onClose(); }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal dep-log-modal" role="dialog" aria-modal="true">
        <div className="m-head">
          <span>
            执行日志 · {project.name}{run.device_name ? ` · ${run.device_name}` : ""}
          </span>
          <div className="spacer" />
          <button className="icon-btn" title="关闭" onClick={onClose}>✕</button>
        </div>
        <div className="m-body dep-log-body">
          <div className="dep-log-head">
            <span className={`dep-badge ${status}`}>
              {TEST_RUN_STATUS_TEXT[status as TestRunStatus] ?? status}
            </span>
            <span className="dep-log-meta">
              {run.mode === "custom" ? "自定义指令" : "直接执行"}
            </span>
            <span className="dep-log-meta">
              {run.host ? `${run.host} · ` : ""}{run.run_id}
            </span>
            {!error && exitCode !== null && (
              <span className="dep-log-meta">退出码 {exitCode}</span>
            )}
            {error && <span className="dep-log-err" title={error}>{error}</span>}
          </div>
          <div className="dep-log-cmd">
            <span className="dep-log-k">执行指令</span>
            <span className="dep-pkg" title={run.command}>{run.command}</span>
          </div>
          <pre className="dep-log-pre" ref={preRef} onScroll={onScroll}>
            {log || "等待输出…"}
          </pre>
          {truncated && (
            <div className="dep-log-trunc">日志较长，仅显示最新的部分</div>
          )}
        </div>
        <div className="m-foot">
          <div className="spacer" />
          {status !== "finished" && status !== "terminated" && onStop && (
            <button className="mini-btn danger" onClick={onStop}>停止</button>
          )}
          {reportPath && onOpenReport && (
            <button className="mini-btn" onClick={onOpenReport}>查看报告</button>
          )}
          {!stick && <button className="mini-btn" onClick={jumpToLatest}>↓ 回到最新</button>}
          <button className="mini-btn" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
  );
}
