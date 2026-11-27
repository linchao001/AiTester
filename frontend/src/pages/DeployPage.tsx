import { useSearchParams } from "react-router-dom";
import AutoTestPane from "./deploy/AutoTestPane";
import DevicePane from "./deploy/DevicePane";
import EnvPane from "./deploy/EnvPane";

type DeployTab = "device" | "env" | "test";

const SECTIONS: { id: DeployTab; icon: string; label: string; desc: string }[] = [
  { id: "device", icon: "🖥", label: "设备管理", desc: "登记测试设备，维护 SSH 连接状态" },
  { id: "env", icon: "🧱", label: "测试环境", desc: "向 SSH 连接正常的设备部署全量安装包" },
  { id: "test", icon: "🧪", label: "自动化测试", desc: "在指定环境上执行自动化用例并查看批次结果" },
];

function isTab(value: string | null): value is DeployTab {
  return value === "device" || value === "env" || value === "test";
}

export default function DeployPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const param = searchParams.get("tab");
  const tab: DeployTab = isTab(param) ? param : "device";
  const section = SECTIONS.find((s) => s.id === tab) ?? SECTIONS[0];

  return (
    <div className="set-page">
      <aside className="set-nav">
        <div className="set-nav-title">环境部署</div>
        {SECTIONS.map((s) => (
          <button
            key={s.id}
            className={s.id === tab ? "set-nav-item on" : "set-nav-item"}
            onClick={() => setSearchParams({ tab: s.id }, { replace: true })}
          >
            <span className="ico">{s.icon}</span>
            <span className="lbl">{s.label}</span>
          </button>
        ))}
      </aside>
      <section className="set-main">
        <div className="set-main-head">
          <div className="set-title">
            <h1>
              {section.icon} {section.label}
            </h1>
            <div className="sub">{section.desc}</div>
          </div>
          <div className="spacer"></div>
          {tab === "test" && <span className="dep-stage">前端骨架 · 示例数据</span>}
        </div>
        <div className="set-main-body">
          {tab === "device" && <DevicePane />}
          {tab === "env" && <EnvPane />}
          {tab === "test" && <AutoTestPane />}
        </div>
      </section>
    </div>
  );
}
