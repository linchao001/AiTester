import type { DeployRecordInfo, Device } from "../../api/client";
import { DEPLOY_STATUS_TEXT, formatDeployTime } from "./utils";

interface DeployRecordsDialogProps {
  device: Device;
  records: DeployRecordInfo[];
  onClose: () => void;
  onOpenLog: (record: DeployRecordInfo) => void;
}

export default function DeployRecordsDialog({
  device, records, onClose, onOpenLog,
}: DeployRecordsDialogProps) {
  return (
    <div className="mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal dep-records-modal" role="dialog" aria-modal="true">
        <div className="m-head"><span>部署记录 · {device.name}</span>
          <div className="spacer" />
          <button className="icon-btn" title="关闭" onClick={onClose}>✕</button>
        </div>
        <div className="m-body">
          {records.length === 0 ? (
            <p className="dep-rec-empty">该设备还没有部署记录。</p>
          ) : (
            <table className="dep-rec-table">
              <thead>
                <tr>
                  <th style={{ width: 140 }}>时间</th>
                  <th>安装包</th>
                  <th style={{ width: 100 }}>结果</th>
                  <th style={{ width: 100 }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {records.map((r) => (
                  <tr key={r.task_id}>
                    <td className="dep-muted">{formatDeployTime(r.started_at)}</td>
                    <td>
                      <span className="dep-pkg" title={r.package_url}>{r.package_url}</span>
                    </td>
                    <td>
                      <span className={`dep-badge ${r.status}`}>{DEPLOY_STATUS_TEXT[r.status]}</span>
                    </td>
                    <td>
                      <button className="mini-btn" onClick={() => onOpenLog(r)}>查看日志</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        <div className="m-foot">
          <span className="m-tip">记录持久化在本地，刷新页面后仍可回看。</span>
          <div className="spacer" />
          <button className="mini-btn" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
  );
}
