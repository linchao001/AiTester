import { useEffect, useState } from "react";
import {
  ApiError,
  postTestProject,
  putTestProject,
  type TestProject,
  type TestProjectFormValues,
} from "../../api/client";

interface TestProjectFormModalProps {
  mode: "create" | "edit";
  project: TestProject | null;
  deviceOptions: { id: string; name: string; connected: boolean }[];
  onClose: () => void;
  onSaved: (msg: string) => void;
}

const SSH_HINT = "例如 git@github.com:org/repo.git 或 ssh://git@host:22/org/repo.git";

/** 与后端 _validate_repo_ssh 同口径：ssh:// URL 或 [user@]host:path 的 scp 形式。 */
function repoError(raw: string): string {
  const value = raw.trim();
  if (!value) return "请填写 git 仓库的 SSH 链接";
  if (/\s/.test(value)) return "git 仓库 SSH 链接不能包含空格或换行";
  if (value.includes("://")) {
    return /^ssh:\/\/[^/\s]+\/\S+$/.test(value)
      ? ""
      : `请填写 SSH 形式的仓库链接，${SSH_HINT}`;
  }
  const sep = value.indexOf(":");
  const left = value.slice(0, sep);
  const right = value.slice(sep + 1);
  if (
    sep <= 0
    || left.includes("/")
    || /^[A-Za-z]$/.test(left)
    || !right.replace(/^\/+/, "")
  ) {
    return `请填写 SSH 形式的仓库链接，${SSH_HINT}`;
  }
  return "";
}

function envToText(vars: Record<string, string>): string {
  return Object.entries(vars).map(([key, value]) => `${key}=${value}`).join("\n");
}

/** 逐行 KEY=VALUE；返回解析结果或第一条错误，交给表单就地提示。 */
function parseEnv(text: string): { env: Record<string, string>; error: string } {
  const env: Record<string, string> = {};
  const lines = text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  for (const line of lines) {
    const index = line.indexOf("=");
    if (index <= 0) {
      return { env, error: `环境变量「${line}」请按 KEY=VALUE 填写` };
    }
    const key = line.slice(0, index).trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) {
      return { env, error: `环境变量名「${key}」不合法，只能包含字母、数字与下划线` };
    }
    env[key] = line.slice(index + 1).trim();
  }
  return { env, error: "" };
}

/** 与后端 _clean_rel_path 同口径：只允许仓库内相对路径。 */
function relPathError(raw: string, label: string): string {
  const value = raw.trim();
  if (!value) return "";
  const normalized = value.replace(/\\/g, "/");
  if (normalized.startsWith("/") || /^[A-Za-z]:/.test(normalized)) {
    return `${label}请填写仓库内的相对路径`;
  }
  if (normalized.split("/").some((part) => part === "..")) {
    return `${label}不能包含「..」`;
  }
  return "";
}

export default function TestProjectFormModal({
  mode, project, deviceOptions, onClose, onSaved,
}: TestProjectFormModalProps) {
  const editing = mode === "edit";
  const [name, setName] = useState(project?.name ?? "");
  const [repoSsh, setRepoSsh] = useState(project?.repo_ssh ?? "");
  const [defaultDeviceId, setDefaultDeviceId] = useState(project?.default_device_id ?? "");
  const [desc, setDesc] = useState(project?.desc ?? "");
  const [advanced, setAdvanced] = useState(false);
  const [workdir, setWorkdir] = useState(project?.workdir ?? "");
  const [command, setCommand] = useState(project?.command ?? "");
  const [pythonVersion, setPythonVersion] = useState(project?.python_version ?? "3.12");
  const [installCommand, setInstallCommand] = useState(project?.install_command ?? "");
  const [envText, setEnvText] = useState(envToText(project?.env_vars ?? {}));
  const [timeoutText, setTimeoutText] = useState(
    project?.timeout == null ? "" : String(project.timeout),
  );
  const [reportEntry, setReportEntry] = useState(project?.report_entry ?? "");
  const [junitPath, setJunitPath] = useState(project?.junit_path ?? "");
  const [rerunFailed, setRerunFailed] = useState(project?.rerun_failed ?? false);
  const [tip, setTip] = useState("");
  const [saving, setSaving] = useState(false);
  const missingDefault = Boolean(defaultDeviceId)
    && !deviceOptions.some((d) => d.id === defaultDeviceId);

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
    if (!name.trim()) return "请填写项目名称";
    const repo = repoError(repoSsh);
    if (repo) return repo;
    const workdirError = relPathError(workdir, "工作目录");
    if (workdirError) return workdirError;
    const reportError = relPathError(reportEntry, "报告入口");
    if (reportError) return reportError;
    const junitError = relPathError(junitPath, "JUnit 路径");
    if (junitError) return junitError;
    if (pythonVersion.trim() && !/^3\.\d{1,2}$/.test(pythonVersion.trim())) {
      return "Python 版本请填写 3.x 形式，例如 3.11 或 3.12";
    }
    if (timeoutText.trim()) {
      const seconds = Number(timeoutText);
      if (!Number.isInteger(seconds) || seconds < 60) {
        return "执行超时需填写不小于 60 的整数秒，留空表示不限制";
      }
    }
    return parseEnv(envText).error;
  }

  async function save() {
    const first = validate();
    if (first) { setTip(first); return; }
    const values: TestProjectFormValues = {
      name: name.trim(),
      desc: desc.trim(),
      repo_ssh: repoSsh.trim(),
      default_device_id: defaultDeviceId,
      workdir: workdir.trim(),
      command: command.trim(),
      python_version: pythonVersion.trim(),
      install_command: installCommand.trim(),
      env_vars: parseEnv(envText).env,
      timeout: timeoutText.trim() ? Number(timeoutText) : null,
      report_entry: reportEntry.trim(),
      junit_path: junitPath.trim(),
      rerun_failed: rerunFailed,
    };
    setSaving(true);
    try {
      if (editing && project) {
        await putTestProject(project.id, values);
        onSaved(`已保存项目「${values.name}」`);
      } else {
        await postTestProject(values);
        onSaved(`已创建项目「${values.name}」`);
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
        <div className="m-head"><span>{editing ? "编辑测试项目" : "新建测试项目"}</span>
          <div className="spacer" />
          <button className="icon-btn" title="关闭" onClick={requestClose} disabled={saving}>✕</button>
        </div>
        <div className="m-body">
          <div className="field">
            <label htmlFor="tpName">项目名称 <span className="req">*</span></label>
            <input id="tpName" type="text" maxLength={30} value={name}
              placeholder="例如：订单接口自动化"
              onChange={(e) => { setName(e.target.value); setTip(""); }} />
          </div>
          <div className="field">
            <label htmlFor="tpRepo">git 仓库 SSH 链接 <span className="req">*</span></label>
            <input id="tpRepo" type="text" spellCheck={false} value={repoSsh}
              placeholder="git@github.com:org/repo.git"
              onChange={(e) => { setRepoSsh(e.target.value); setTip(""); }} />
            <div className="hint">
              只登记链接，创建时不克隆仓库。{SSH_HINT}
            </div>
          </div>
          <div className="field">
            <label htmlFor="tpDevice">默认关联设备</label>
            <select id="tpDevice" value={defaultDeviceId}
              onChange={(e) => { setDefaultDeviceId(e.target.value); setTip(""); }}>
              <option value="">不指定</option>
              {missingDefault && (
                <option value={defaultDeviceId}>设备已失效，请重新选择</option>
              )}
              {deviceOptions.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}{d.connected ? "" : "（未连接）"}
                </option>
              ))}
            </select>
            <div className="hint">
              {deviceOptions.length === 0
                ? "还没有登记测试设备，可先到「设备管理」新增；也可以先留空。"
                : "执行时默认使用该设备，可在执行弹窗里临时更换；留空表示执行时再选。"}
            </div>
          </div>
          <div className="field">
            <label htmlFor="tpDesc">项目描述</label>
            <textarea id="tpDesc" maxLength={200} value={desc}
              placeholder="一句话说明这个项目的测试范围"
              onChange={(e) => { setDesc(e.target.value); setTip(""); }} />
          </div>

          <div className="field">
            <button type="button" className={advanced ? "mini-btn on" : "mini-btn"}
              onClick={() => setAdvanced((prev) => !prev)}>
              {advanced ? "▾ 收起执行档案" : "▸ 展开执行档案（高级）"}
            </button>
            <div className="hint">
              不填时按 ZFrame 默认行为执行：仓库根的 requirements.txt、Python 3.12、pytest 与
              reports/latest.json 报告。
            </div>
          </div>

          {advanced && (
            <>
              <div className="field">
                <label htmlFor="tpWorkdir">执行目录（相对仓库根）</label>
                <input id="tpWorkdir" type="text" className="mono" spellCheck={false}
                  value={workdir} placeholder="留空=仓库根，例如 qa/api"
                  onChange={(e) => { setWorkdir(e.target.value); setTip(""); }} />
              </div>
              <div className="field">
                <label htmlFor="tpCommand">默认指令</label>
                <input id="tpCommand" type="text" className="mono" spellCheck={false}
                  value={command} placeholder="例如 pytest -q --ip {ip}"
                  onChange={(e) => { setCommand(e.target.value); setTip(""); }} />
                <div className="hint">
                  {"{ip}"} 会替换成所选的执行设备主机；留空表示执行时必须手填。
                </div>
              </div>
              <div className="field">
                <label htmlFor="tpPython">Python 版本</label>
                <input id="tpPython" type="text" className="mono" spellCheck={false}
                  value={pythonVersion} placeholder="3.12"
                  onChange={(e) => { setPythonVersion(e.target.value); setTip(""); }} />
                <div className="hint">留空表示使用本机 Python 解释器。</div>
              </div>
              <div className="field">
                <label htmlFor="tpInstall">依赖安装指令</label>
                <input id="tpInstall" type="text" className="mono" spellCheck={false}
                  value={installCommand} placeholder="留空=自动探测 uv.lock / requirements.txt / pyproject.toml"
                  onChange={(e) => { setInstallCommand(e.target.value); setTip(""); }} />
              </div>
              <div className="field">
                <label htmlFor="tpJunit">JUnit 路径</label>
                <input id="tpJunit" type="text" className="mono" spellCheck={false}
                  value={junitPath} placeholder="留空=pytest 时用 reports/junit-<run_id>.xml"
                  onChange={(e) => { setJunitPath(e.target.value); setTip(""); }} />
              </div>
              <div className="field">
                <label htmlFor="tpReport">报告入口</label>
                <input id="tpReport" type="text" className="mono" spellCheck={false}
                  value={reportEntry} placeholder="留空=ZFrame 的 reports/latest.json"
                  onChange={(e) => { setReportEntry(e.target.value); setTip(""); }} />
                <div className="hint">相对执行目录的 html 文件，用于「查看报告」。</div>
              </div>
              <div className="field">
                <label htmlFor="tpTimeout">执行超时（秒）</label>
                <input id="tpTimeout" type="number" className="mono" min={60}
                  value={timeoutText} placeholder="留空=不限制"
                  onChange={(e) => { setTimeoutText(e.target.value); setTip(""); }} />
                <div className="hint">留空表示不限制执行时长；填写时需不小于 60 秒。</div>
              </div>
              <div className="field">
                <label>执行记录操作</label>
                <div className="agent-opts">
                  <label className={rerunFailed ? "on" : ""}>
                    <input
                      type="checkbox"
                      checked={rerunFailed}
                      onChange={(e) => { setRerunFailed(e.target.checked); setTip(""); }}
                    />
                    允许「重跑失败用例」
                  </label>
                </div>
                <div className="hint">
                  开启后，执行记录里对已生成报告的执行给出该操作：按报告只重跑 Failed/Error 的用例。
                  默认关闭。
                </div>
                <div className="dep-alert" role="alert">
                  <span>
                    ⚠️ 强提示：需要测试项目本身支持「根据报告重跑」能力（ZFrame 的
                    --from-report 参数）。项目脚本不具备该能力时，开启此开关也无法重跑。
                  </span>
                </div>
              </div>
              <div className="field">
                <label htmlFor="tpEnv">环境变量</label>
                <textarea id="tpEnv" className="mono" spellCheck={false} rows={3}
                  value={envText} placeholder={"逐行 KEY=VALUE，例如：\nBASE_URL=http://10.0.0.1"}
                  onChange={(e) => { setEnvText(e.target.value); setTip(""); }} />
                <div className="hint">
                  值以明文保存在本机项目台账；执行日志只记录变量名，不打印值。
                </div>
              </div>
            </>
          )}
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
