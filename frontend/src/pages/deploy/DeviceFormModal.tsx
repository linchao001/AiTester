import { useEffect, useState } from "react";
import {
  ApiError,
  DEVICE_KINDS,
  postDevice,
  putDevice,
  type Device,
  type DeviceFormValues,
  type DeviceKind,
} from "../../api/client";

interface DeviceFormModalProps {
  mode: "create" | "edit";
  device: Device | null;
  onClose: () => void;
  onSaved: (msg: string) => void;
}

export default function DeviceFormModal({
  mode, device, onClose, onSaved,
}: DeviceFormModalProps) {
  const editing = mode === "edit";
  const [name, setName] = useState(device?.name ?? "");
  const [kind, setKind] = useState<DeviceKind>(device?.kind ?? DEVICE_KINDS[0]);
  const [addr, setAddr] = useState(device?.addr ?? "");
  const [tip, setTip] = useState("");
  const [saving, setSaving] = useState(false);

  function requestClose() {
    if (saving) return;
    onClose();
  }

  useEffect(() => {
    function onKey(e: KeyboardEvent) { if (e.key === "Escape") requestClose(); }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, saving]);

  function validate(): string {
    if (!name.trim()) return "请填写设备名称";
    if (!addr.trim()) return "请填写设备地址";
    return "";
  }

  async function save() {
    const first = validate();
    if (first) { setTip(first); return; }
    const values: DeviceFormValues = {
      name: name.trim(),
      kind,
      addr: addr.trim(),
    };
    setSaving(true);
    try {
      if (editing && device) {
        await putDevice(device.id, values);
        onSaved(`已保存设备「${values.name}」`);
      } else {
        await postDevice(values);
        onSaved(`已新增设备「${values.name}」`);
      }
    } catch (err) {
      setTip(err instanceof ApiError ? err.message : String(err));
      setSaving(false);
      return;
    }
    setSaving(false);
    onClose();
  }

  return (
    <div className="mask" onMouseDown={(e) => { if (e.target === e.currentTarget) requestClose(); }}>
      <div className="modal" role="dialog" aria-modal="true">
        <div className="m-head"><span>{editing ? "编辑设备" : "新增设备"}</span>
          <div className="spacer" />
          <button className="icon-btn" title="关闭" onClick={requestClose} disabled={saving}>✕</button>
        </div>
        <div className="m-body">
          <div className="field">
            <label htmlFor="dfName">设备名称 <span className="req">*</span></label>
            <input id="dfName" type="text" maxLength={30} value={name}
              placeholder="例如：Android-Pixel7-01"
              onChange={(e) => { setName(e.target.value); setTip(""); }} />
          </div>
          <div className="field">
            <label htmlFor="dfKind">设备类型 <span className="req">*</span></label>
            <select id="dfKind" value={kind}
              onChange={(e) => { setKind(e.target.value as DeviceKind); setTip(""); }}>
              {DEVICE_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
            <div className="hint">
              连接状态按类型默认 SSH 账号探测：M50 用 sky，1684 用 linaro。
            </div>
          </div>
          <div className="field">
            <label htmlFor="dfAddr">设备地址 <span className="req">*</span></label>
            <input id="dfAddr" type="text" spellCheck={false} value={addr}
              placeholder="例如 192.168.112.201"
              onChange={(e) => { setAddr(e.target.value); setTip(""); }} />
            <div className="hint">
              填 IP 或主机名；系统会用默认 SSH 账号登录该地址，能成功认证才视为已连接。
            </div>
          </div>
        </div>
        <div className="m-foot">
          <span className="m-tip">{tip}</span>
          <div className="spacer" />
          <button className="mini-btn" onClick={requestClose} disabled={saving}>取消</button>
          <button className="btn-primary" onClick={() => void save()} disabled={saving}>
            {saving ? "保存中…" : "保存"}
          </button>
        </div>
      </div>
    </div>
  );
}
