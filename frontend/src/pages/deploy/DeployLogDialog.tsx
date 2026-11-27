import { useEffect, useRef, useState } from "react";
import {
  getDeployRecordLog,
  type DeployRecordInfo,
  type DeployStatus,
  type Device,
} from "../../api/client";
import { DEPLOY_STATUS_TEXT } from "./utils";

interface DeployLogDialogProps {
  device: Device;
  record: DeployRecordInfo;
  onClose: () => void;
}

export default function DeployLogDialog({ device, record, onClose }: DeployLogDialogProps) {
  const [log, setLog] = useState("");
  const [status, setStatus] = useState<DeployStatus>(record.status);
  const [error, setError] = useState(record.error);
  const [stick, setStick] = useState(true);
  const preRef = useRef<HTMLPreElement>(null);
  const offsetRef = useRef(0);
  const logRef = useRef("");
  const cancelledRef = useRef(false);

  async function pull() {
    try {
      const res = await getDeployRecordLog(record.task_id, offsetRef.current);
      if (cancelledRef.current) return;
      offsetRef.current = res.next_offset;
      logRef.current += res.log;
      setLog(logRef.current);
      setStatus(res.status);
      setError(res.error);
    } catch (err) {
      if (!cancelledRef.current) setError(err instanceof Error ? err.message : String(err));
    }
  }

  useEffect(() => {
    cancelledRef.current = false;
    void pull();
    return () => { cancelledRef.current = true; };
  }, [record.task_id]);

  useEffect(() => {
    if (status !== "running") return;
    const id = window.setInterval(() => { void pull(); }, 1000);
    return () => window.clearInterval(id);
  }, [status, record.task_id]);

  useEffect(() => {
    const pre = preRef.current;
    if (pre && stick) pre.scrollTop = pre.scrollHeight;
  }, [log, stick]);

  /** 只有原本停在底部才继续跟随；用户往上翻阅时不再被新日志拉回底部。 */
  function onScroll() {
    const pre = preRef.current;
    if (!pre) return;
    setStick(pre.scrollHeight - pre.scrollTop - pre.clientHeight < 32);
  }

  function jumpToLatest() {
    const pre = preRef.current;
    if (pre) pre.scrollTop = pre.scrollHeight;
    setStick(true);
  }

  return (
    <div className="mask" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal dep-log-modal" role="dialog" aria-modal="true">
        <div className="m-head"><span>部署日志 · {device.name}</span>
          <div className="spacer" />
          <button className="icon-btn" title="关闭" onClick={onClose}>✕</button>
        </div>
        <div className="m-body dep-log-body">
          <div className="dep-log-head">
            <span className={`dep-badge ${status}`}>{DEPLOY_STATUS_TEXT[status]}</span>
            <span className="dep-log-meta">{record.host} · {record.task_id}</span>
            {error && <span className="dep-log-err" title={error}>{error}</span>}
          </div>
          <pre className="dep-log-pre" ref={preRef} onScroll={onScroll}>
            {log || "等待输出…"}
          </pre>
        </div>
        <div className="m-foot">
          <span className="m-tip dep-pkg" title={record.package_url}>安装包：{record.package_url}</span>
          <div className="spacer" />
          {!stick && <button className="mini-btn" onClick={jumpToLatest}>↓ 回到最新</button>}
          <button className="mini-btn" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
  );
}
