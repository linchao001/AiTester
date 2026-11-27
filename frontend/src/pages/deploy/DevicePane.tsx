import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  deleteDevice,
  getDevices,
  type ConnectionStatus,
  type Device,
} from "../../api/client";
import PageState from "../../components/PageState";
import DeviceFormModal from "./DeviceFormModal";

const STATUS_TEXT: Record<ConnectionStatus, string> = {
  connected: "已连接",
  disconnected: "未连接",
};

const FILTERS: { id: "all" | ConnectionStatus; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "connected", label: "已连接" },
  { id: "disconnected", label: "未连接" },
];

function statusOf(d: Device): ConnectionStatus {
  return d.connected ? "connected" : "disconnected";
}

export default function DevicePane() {
  const [devices, setDevices] = useState<Device[]>([]);
  const [keyword, setKeyword] = useState("");
  const [filter, setFilter] = useState<"all" | ConnectionStatus>("all");
  const [modal, setModal] = useState<{ mode: "create" | "edit"; device: Device | null } | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [toastMsg, setToastMsg] = useState("");
  const toastTimer = useRef<number>();

  const toast = useCallback((msg: string) => {
    setToastMsg(msg);
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToastMsg(""), 2200);
  }, []);

  const reload = useCallback(async () => {
    setRefreshing(true);
    try {
      const res = await getDevices();
      setDevices(res.devices);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRefreshing(false);
      setLoaded(true);
    }
  }, []);

  useEffect(() => { void reload(); }, [reload]);
  useEffect(() => () => { window.clearTimeout(toastTimer.current); }, []);

  const shown = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    return devices.filter(
      (d) =>
        (filter === "all" || statusOf(d) === filter) &&
        (!q || d.name.toLowerCase().includes(q) || d.addr.toLowerCase().includes(q)),
    );
  }, [devices, keyword, filter]);

  async function onRemove(d: Device) {
    if (!window.confirm(`移除设备「${d.name}」？移除后不再参与自动化执行，删除后不可恢复。`)) return;
    try {
      await deleteDevice(d.id);
      toast(`已移除设备「${d.name}」`);
      void reload();
    } catch (err) {
      toast(err instanceof ApiError ? err.message : String(err));
    }
  }

  return (
    <div className="dep-body">
      <div className="dep-toolbar">
        <div className="search">
          <span className="mag">🔍</span>
          <input
            placeholder="搜索设备名称或地址"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        <div className="dep-seg">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              className={f.id === filter ? "mini-btn on" : "mini-btn"}
              onClick={() => setFilter(f.id)}
            >
              {f.label}
            </button>
          ))}
        </div>
        <div className="spacer" />
        <button className="mini-btn" disabled={refreshing} onClick={() => void reload()}>
          {refreshing ? "探测中…" : "↻ 刷新 SSH 状态"}
        </button>
        <button
          className="btn-primary"
          onClick={() => setModal({ mode: "create", device: null })}
        >
          ＋ 新增设备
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
      {loaded && !error && devices.length === 0 && (
        <PageState
          icon="🖥"
          title="还没有设备"
          desc="登记可执行自动化的测试设备。系统按设备类型使用默认 SSH 账号探测，能成功登录才视为已连接。"
          actions={
            <button className="btn-primary" onClick={() => setModal({ mode: "create", device: null })}>
              ＋ 新增设备
            </button>
          }
        />
      )}
      {!error && devices.length > 0 && shown.length === 0 && (
        <PageState
          icon="🔍"
          title="没有匹配的设备"
          desc="调整搜索关键词或 SSH 连接状态筛选。"
        />
      )}
      {!error && shown.length > 0 && (
        <div className="p-table">
          <table>
            <thead>
              <tr>
                <th style={{ width: 190 }}>设备名称</th>
                <th style={{ width: 190 }}>类型</th>
                <th style={{ width: 170 }}>设备地址</th>
                <th style={{ width: 170 }}>SSH 连接状态</th>
                <th style={{ width: 150 }}>最近更新</th>
                <th style={{ width: 130 }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((d) => (
                <tr key={d.id}>
                  <td>
                    <span className="p-name">{d.name}</span>
                  </td>
                  <td className="p-desc">{d.kind || <span className="p-none">未填写</span>}</td>
                  <td>
                    <span className="p-dir" title={d.addr}>
                      {d.addr}
                    </span>
                  </td>
                  <td>
                    <span className={`dep-badge ${statusOf(d)}`}>{STATUS_TEXT[statusOf(d)]}</span>
                    {d.connected && d.latency_ms !== null && (
                      <span className="dep-latency">{d.latency_ms} ms</span>
                    )}
                    {!d.connected && d.probe_reason && (
                      <div className="dep-reason" title={d.probe_reason}>{d.probe_reason}</div>
                    )}
                  </td>
                  <td className="dep-muted">{d.updated}</td>
                  <td>
                    <div className="row-acts">
                      <button className="mini-btn" onClick={() => setModal({ mode: "edit", device: d })}>
                        编辑
                      </button>
                      <button className="mini-btn danger" onClick={() => void onRemove(d)}>
                        移除
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <p className="dep-tip">
        SSH 连接状态每次打开列表时实时探测：按设备类型使用默认 SSH 账号（M50 sky / 1684 linaro）
        登录一次，认证成功才视为已连接；认证失败、连接超时或端口拒绝都会显示未连接及原因。
      </p>

      {modal && (
        <DeviceFormModal
          mode={modal.mode}
          device={modal.device}
          onClose={() => setModal(null)}
          onSaved={(msg) => { toast(msg); void reload(); }}
        />
      )}
      {toastMsg && <div className="toast show">{toastMsg}</div>}
    </div>
  );
}
