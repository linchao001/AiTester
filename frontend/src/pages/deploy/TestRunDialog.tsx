import { useEffect, useState } from "react";
import { ApiError, type DeviceKind, type TestProject } from "../../api/client";

export interface TestRunPayload {
  mode: "direct" | "custom";
  deviceId: string;
  command: string;
}

interface TestRunDialogProps {
  project: TestProject;
  devices: {
    id: string;
    name: string;
    connected: boolean;
    addr: string;
    kind: DeviceKind;
  }[];
  onClose: () => void;
  onStart: (payload: TestRunPayload) => Promise<void>;
}

/** 设备地址只存 host[:port]；拼执行指令时取主机部分，去掉端口。 */
function hostOf(addr: string): string {
  const bracket = addr.match(/^\[([^\]]+)\](?::\d+)?$/);
  if (bracket) return bracket[1];
  const withPort = addr.match(/^([^:]+):\d+$/);
  return withPort ? withPort[1] : addr;
}

/** 项目配置了默认指令就用它（替换 {ip}）；否则按设备类型回退到内置生成。 */
function buildCommand(
  device: { addr: string; kind: DeviceKind }, template: string,
): string {
  const host = hostOf(device.addr);
  const saved = template.trim();
  if (saved) return saved.replace(/\{ip\}/g, host);
  const base = `pytest -q --ip ${host}`;
  return device.kind === "1684"
    ? `${base} --config ./config/product1684.yaml`
    : base;
}

export default function TestRunDialog({
  project, devices, onClose, onStart,
}: TestRunDialogProps) {
  const available = devices.filter((d) => d.connected);
  const preferred = available.find((d) => d.id === project.default_device_id);
  const [mode, setMode] = useState<TestRunPayload["mode"]>("direct");
  const [deviceId, setDeviceId] = useState(preferred?.id ?? "");
  const [directCommand, setDirectCommand] = useState(
    preferred ? buildCommand(preferred, project.command) : ""
  );
  const [customCommand, setCustomCommand] = useState("");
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

  function chooseMode(next: TestRunPayload["mode"]) {
    setMode(next);
    setTip("");
  }

  function chooseDevice(id: string) {
    setDeviceId(id);
    const device = available.find((d) => d.id === id);
    setDirectCommand(device ? buildCommand(device, project.command) : "");
    setTip("");
  }

  async function start() {
    let payload: TestRunPayload;
    if (mode === "direct") {
      if (!deviceId) { setTip("请选择执行设备"); return; }
      if (!directCommand.trim()) { setTip("请填写执行指令"); return; }
      payload = { mode, deviceId, command: directCommand.trim() };
    } else {
      if (!customCommand.trim()) { setTip("请填写自定义指令"); return; }
      payload = { mode, deviceId: "", command: customCommand.trim() };
    }
    setStarting(true);
    try {
      await onStart(payload);
    } catch (err) {
      setTip(err instanceof ApiError ? err.message : String(err));
      setStarting(false);
      return;
    }
    setStarting(false);
    onClose();
  }

  const canStart = mode === "direct"
    ? available.length > 0 && Boolean(deviceId) && Boolean(directCommand.trim())
    : Boolean(customCommand.trim());
  const selectedDevice = available.find((d) => d.id === deviceId);

  return (
    <div className="mask" onMouseDown={(e) => { if (e.target === e.currentTarget) requestClose(); }}>
      <div className="modal" role="dialog" aria-modal="true">
        <div className="m-head"><span>执行 · {project.name}</span>
          <div className="spacer" />
          <button className="icon-btn" title="关闭" onClick={requestClose} disabled={starting}>✕</button>
        </div>
        <div className="m-body">
          <div className="field">
            <label>执行方式</label>
            <div className="dep-seg">
              <button type="button"
                className={mode === "direct" ? "mini-btn on" : "mini-btn"}
                onClick={() => chooseMode("direct")}>
                直接执行
              </button>
              <button type="button"
                className={mode === "custom" ? "mini-btn on" : "mini-btn"}
                onClick={() => chooseMode("custom")}>
                自定义指令
              </button>
            </div>
          </div>

          {mode === "direct" ? (
            <>
              <div className="dep-alert" role="alert">
                ⚠️ 请检查执行指令：如果指令不是预期的，请切换到「自定义指令」执行。
              </div>
              <div className="field">
                <label htmlFor="trDevice">执行设备 <span className="req">*</span></label>
                {available.length === 0 ? (
                  <div className="hint">
                    没有已连接的设备，请先到「设备管理」连接设备后再执行。
                  </div>
                ) : (
                  <select id="trDevice" value={deviceId}
                    onChange={(e) => chooseDevice(e.target.value)}>
                    <option value="">请选择设备</option>
                    {available.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                  </select>
                )}
              </div>
              <div className="field">
                <label htmlFor="trCommand">执行指令 <span className="req">*</span></label>
                <input id="trCommand" type="text" className="mono" spellCheck={false}
                  value={directCommand}
                  placeholder="项目默认指令或按所选设备自动生成，可手动修改"
                  onChange={(e) => { setDirectCommand(e.target.value); setTip(""); }} />
                <div className="hint">
                  指令来自项目执行档案（{"{ip}"} 已替换成所选设备主机），可临时修改；
                  档案未配置默认指令时按设备类型自动生成。
                </div>
                {selectedDevice?.kind === "1684" && !project.command.trim() && (
                  <div className="hint">
                    1684 设备默认附带 --config ./config/product1684.yaml；
                    若仓库中的文件名或路径不同，请直接修改执行指令。
                  </div>
                )}
              </div>
            </>
          ) : (
            <div className="field">
              <label htmlFor="trCustom">自定义指令 <span className="req">*</span></label>
              <textarea id="trCustom" className="mono" spellCheck={false} rows={3}
                value={customCommand}
                placeholder="例如：pytest -q --ip 192.168.112.201"
                onChange={(e) => { setCustomCommand(e.target.value); setTip(""); }} />
              <div className="hint">
                不选择执行设备，执行指令由你自行编写；pytest 命令会自动追加
                JUnit 输出并统计用例。
              </div>
            </div>
          )}
        </div>
        <div className="m-foot">
          <span className="m-tip">{tip}</span>
          <div className="spacer" />
          <button className="mini-btn" onClick={requestClose} disabled={starting}>取消</button>
          <button className="btn-primary" onClick={() => void start()}
            disabled={starting || !canStart}>
            {starting ? "启动中…" : "开始执行"}
          </button>
        </div>
      </div>
    </div>
  );
}
