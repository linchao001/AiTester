import { useEffect } from "react";
import type { TestProject, TestRunInfo } from "../../api/client";

interface TestRunReportDialogProps {
  project: TestProject;
  run: TestRunInfo;
  onClose: () => void;
}

export default function TestRunReportDialog({
  project, run, onClose,
}: TestRunReportDialogProps) {
  // 后端按实际生成的报告文件名重定向，不再假定入口叫 report.html
  const url = `/api/test-runs/${run.run_id}/report`;

  useEffect(() => {
    function onKey(e: KeyboardEvent) { if (e.key === "Escape") onClose(); }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal dep-report-modal" role="dialog" aria-modal="true">
        <div className="m-head">
          <span>
            执行报告 · {project.name}{run.device_name ? ` · ${run.device_name}` : ""}
          </span>
          <div className="spacer" />
          <button
            className="mini-btn"
            onClick={() => window.open(url, "_blank", "noopener,noreferrer")}
          >
            新窗口打开
          </button>
          <button className="icon-btn" title="关闭" onClick={onClose}>✕</button>
        </div>
        <div className="m-body dep-report-body">
          <iframe className="dep-report-frame" title="执行报告" src={url} />
        </div>
      </div>
    </div>
  );
}
