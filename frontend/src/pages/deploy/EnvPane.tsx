import { useCallback, useEffect, useMemo, useState } from "react";
import {
  getDeployRecords,
  getDevices,
  postDeployTasks,
  type DeployRecordInfo,
  type Device,
} from "../../api/client";
import PageState from "../../components/PageState";
import DeployDialog from "./DeployDialog";
import DeployLogDialog from "./DeployLogDialog";
import DeployRecordsDialog from "./DeployRecordsDialog";

function latestRecord(records: DeployRecordInfo[], deviceId: string): DeployRecordInfo | null {
  let latest: DeployRecordInfo | null = null;
  for (const r of records) {
    if (r.device_id !== deviceId) continue;
    if (!latest || r.started_at > latest.started_at) latest = r;
  }
  return latest;
}

function deployStatus(record: DeployRecordInfo | null): { key: string; text: string } {
  if (!record) return { key: "undeployed", text: "未部署" };
  if (record.status === "running") return { key: "running", text: "部署中" };
  if (record.status === "failed") return { key: "failed", text: "部署失败" };
  return { key: "succeeded", text: "部署成功" };
}

export default function EnvPane() {
  const [devices, setDevices] = useState<Device[]>([]);
  const [records, setRecords] = useState<DeployRecordInfo[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [dialog, setDialog] = useState<{ ids: string[]; batch: boolean } | null>(null);
  const [recordsDevice, setRecordsDevice] = useState<Device | null>(null);
  const [logTarget, setLogTarget] = useState<{ device: Device; record: DeployRecordInfo } | null>(null);

  const reloadRecords = useCallback(async () => {
    try {
      const res = await getDeployRecords();
      setRecords(res.records);
    } catch {
      // 记录刷新失败不覆盖设备列表错误；下一次轮询会重试
    }
  }, []);

  const reload = useCallback(async () => {
    setRefreshing(true);
    try {
      const [devRes, recRes] = await Promise.all([getDevices(), getDeployRecords()]);
      setDevices(devRes.devices);
      setRecords(recRes.records);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRefreshing(false);
      setLoaded(true);
    }
  }, []);

  useEffect(() => { void reload(); }, [reload]);

  const connected = useMemo(() => devices.filter((d) => d.connected), [devices]);
  const hasRunning = records.some((r) => r.status === "running");

  useEffect(() => {
    if (!hasRunning) return;
    const id = window.setInterval(() => { void reloadRecords(); }, 2000);
    return () => window.clearInterval(id);
  }, [hasRunning, reloadRecords]);

  async function startDeploy(ids: string[], packageUrl: string) {
    await postDeployTasks(ids, packageUrl);
    await reloadRecords();
  }

  const dialogDevices = dialog
    ? connected.filter((d) => dialog.batch || dialog.ids.includes(d.id))
        .map((d) => ({ id: d.id, name: d.name }))
    : [];
  const deviceRecords = recordsDevice
    ? records.filter((r) => r.device_id === recordsDevice.id)
    : [];

  return (
    <div className="dep-body">
      <div className="dep-toolbar">
        <span className="dep-count">共 {connected.length} 台可部署设备</span>
        <div className="spacer" />
        <button className="mini-btn" disabled={refreshing} onClick={() => void reload()}>
          {refreshing ? "刷新中…" : "↻ 刷新设备"}
        </button>
        <button
          className="btn-primary"
          disabled={connected.length === 0}
          onClick={() => setDialog({ ids: connected.map((d) => d.id), batch: true })}
        >
          ⇪ 批量部署
        </button>
      </div>

      {error && (
        <PageState
          icon="⚠️"
          title="设备列表加载失败"
          desc={error}
          actions={<button className="btn-primary" onClick={() => void reload()}>↻ 重试</button>}
        />
      )}
      {loaded && !error && connected.length === 0 && (
        <PageState
          icon="🧱"
          title="没有可部署的设备"
          desc="请先在「设备管理」里登记设备；SSH 连接状态为已连接的设备才会出现在这里。"
        />
      )}
      {!error && connected.length > 0 && (
        <div className="p-table">
          <table>
            <thead>
              <tr>
                <th style={{ width: 190 }}>设备名称</th>
                <th style={{ width: 120 }}>类型</th>
                <th style={{ width: 170 }}>设备地址</th>
                <th style={{ width: 180 }}>最新部署状态</th>
                <th style={{ width: 150 }}>最近更新</th>
                <th style={{ width: 210 }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {connected.map((d) => {
                const state = deployStatus(latestRecord(records, d.id));
                return (
                  <tr key={d.id}>
                    <td><span className="p-name">{d.name}</span></td>
                    <td className="p-desc">{d.kind}</td>
                    <td>
                      <span className="p-dir" title={d.addr}>{d.addr}</span>
                    </td>
                    <td>
                      <span className={`dep-badge ${state.key}`}>{state.text}</span>
                    </td>
                    <td className="dep-muted">{d.updated}</td>
                    <td>
                      <div className="row-acts">
                        <button className="mini-btn" onClick={() => setDialog({ ids: [d.id], batch: false })}>
                          部署环境
                        </button>
                        <button className="mini-btn" onClick={() => setRecordsDevice(d)}>
                          部署记录
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <p className="dep-tip">
        只展示 SSH 连接正常的设备，部署状态取该设备最近一次部署结果。部署会通过 SSH 在设备上清空
        /data2/zhb、下载全量安装包、解压并执行 setup.sh；每次部署都会记录时间、安装包与结果，
        日志可在「部署记录」里回看。
      </p>

      {dialog && (
        <DeployDialog
          title={dialog.batch ? "批量部署" : "部署环境"}
          devices={dialogDevices}
          initialIds={dialog.ids}
          selectable={dialog.batch}
          onClose={() => setDialog(null)}
          onStart={(ids, url) => startDeploy(ids, url)}
        />
      )}
      {recordsDevice && (
        <DeployRecordsDialog
          device={recordsDevice}
          records={deviceRecords}
          onClose={() => setRecordsDevice(null)}
          onOpenLog={(record) => setLogTarget({ device: recordsDevice, record })}
        />
      )}
      {logTarget && (
        <DeployLogDialog
          device={logTarget.device}
          record={logTarget.record}
          onClose={() => setLogTarget(null)}
        />
      )}
    </div>
  );
}
