import { useEffect, useState } from "react";
import { ApiError } from "../../api/client";

interface DeployDialogProps {
  title: string;
  devices: { id: string; name: string }[];
  initialIds: string[];
  selectable: boolean;
  onClose: () => void;
  onStart: (deviceIds: string[], packageUrl: string) => Promise<void>;
}

export default function DeployDialog({
  title, devices, initialIds, selectable, onClose, onStart,
}: DeployDialogProps) {
  const [packageUrl, setPackageUrl] = useState("");
  const [selected, setSelected] = useState<string[]>(initialIds);
  const [tip, setTip] = useState("");
  const [starting, setStarting] = useState(false);

  function requestClose() {
    if (starting) return;
    onClose();
  }

  useEffect(() => {
    function onKey(e: KeyboardEvent) { if (e.key === "Escape") requestClose(); }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, starting]);

  function toggle(id: string) {
    setSelected((prev) => (
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    ));
    setTip("");
  }

  function validate(): string {
    if (selectable && selected.length === 0) return "请至少选择一台设备";
    if (!packageUrl.trim()) return "请填写全量安装包地址";
    if (!/^https?:\/\/\S+$/.test(packageUrl.trim())) {
      return "安装包地址必须以 http:// 或 https:// 开头";
    }
    return "";
  }

  async function start() {
    const first = validate();
    if (first) { setTip(first); return; }
    setStarting(true);
    try {
      await onStart(selected, packageUrl.trim());
    } catch (err) {
      setTip(err instanceof ApiError ? err.message : String(err));
      setStarting(false);
      return;
    }
    setStarting(false);
    onClose();
  }

  return (
    <div className="mask" onMouseDown={(e) => { if (e.target === e.currentTarget) requestClose(); }}>
      <div className="modal" role="dialog" aria-modal="true">
        <div className="m-head"><span>{title}</span>
          <div className="spacer" />
          <button className="icon-btn" title="关闭" onClick={requestClose} disabled={starting}>✕</button>
        </div>
        <div className="m-body">
          {selectable && (
            <div className="field">
              <label>部署设备 <span className="req">*</span></label>
              <div className="dep-pick-bar">
                <span>已选 {selected.length} / {devices.length} 台</span>
                <div className="spacer" />
                <button className="mini-btn" onClick={() => setSelected(devices.map((d) => d.id))}>
                  全选
                </button>
                <button className="mini-btn" onClick={() => { setSelected([]); setTip(""); }}>
                  清空
                </button>
              </div>
              <div className="agent-opts dep-device-pick">
                {devices.map((d) => (
                  <label key={d.id} className={selected.includes(d.id) ? "on" : ""}>
                    <input type="checkbox" checked={selected.includes(d.id)}
                      onChange={() => toggle(d.id)} />
                    {d.name}
                  </label>
                ))}
              </div>
            </div>
          )}
          <div className="field">
            <label htmlFor="depUrl">全量安装包地址 <span className="req">*</span></label>
            <input id="depUrl" type="text" spellCheck={false} value={packageUrl}
              placeholder="例如 https://pkgs.qifeng.ai/zhb/install_2.1.1.tar"
              onChange={(e) => { setPackageUrl(e.target.value); setTip(""); }} />
            <div className="hint">
              设备侧会从该地址下载安装包并执行 setup.sh；当前部署目标：
              {devices.filter((d) => selected.includes(d.id)).map((d) => d.name).join("、") || "无"}。
            </div>
          </div>
        </div>
        <div className="m-foot">
          <span className="m-tip">{tip}</span>
          <div className="spacer" />
          <button className="mini-btn" onClick={requestClose} disabled={starting}>取消</button>
          <button className="btn-primary" onClick={() => void start()} disabled={starting}>
            {starting ? "创建任务…" : "开始部署"}
          </button>
        </div>
      </div>
    </div>
  );
}
