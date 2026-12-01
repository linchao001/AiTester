import { useCallback, useEffect, useState } from "react";
import { Navigate, NavLink, Route, Routes, useNavigate } from "react-router-dom";
import { getHealth, type HealthResponse } from "./api/client";
import ChatPage from "./pages/ChatPage";
import DeployPage from "./pages/DeployPage";
import KbPage from "./pages/KbPage";
import ProjectsPage from "./pages/ProjectsPage";
import SettingsPage from "./pages/SettingsPage";
import "./App.css";

const tabs = [
  { to: "/deploy", label: "🧰 测试工作台" },
  { to: "/chat", label: "💬 聊天" },
  { to: "/kb", label: "📚 知识库" },
  { to: "/projects", label: "🗂 项目管理" },
  { to: "/settings", label: "⚙ 设置" },
];

const HEALTH_RETRY_MS = 3000;

export default function App() {
  const navigate = useNavigate();
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  const refreshHealth = useCallback(() => {
    getHealth()
      .then((h) => {
        setHealth(h);
        setHealthError(null);
      })
      .catch((e: Error) => setHealthError(e.message));
  }, []);

  // 首次成功之前自己爬：挂载时后端还没起（或中途重启）会让 health 永远停在 null，
  // 于是每个 guard() 都把「后端活着」报成「后端未就绪」，只能靠用户手动刷新页面。
  // 成功一次即停（依赖里的 health 变化会清掉定时器）→ 就绪后零后台流量。
  useEffect(() => {
    if (health) return;
    refreshHealth();
    const id = setInterval(refreshHealth, HEALTH_RETRY_MS);
    return () => clearInterval(id);
  }, [health, refreshHealth]);

  return (
    <div className="app">
      <header className="topbar">
        <div className="logo">
          <b>Ai</b>Tester{" "}
          <span style={{ fontWeight: 500, fontSize: 13, color: "var(--text-2)" }}>测试智能体</span>
        </div>
        <span className="ver">v0.1 MVP</span>
        <nav className="nav-tabs">
          {tabs.map((t) => (
            <NavLink
              key={t.to}
              to={t.to}
              className={({ isActive }) => (isActive ? "nav-tab on" : "nav-tab")}
            >
              {t.label}
            </NavLink>
          ))}
        </nav>
        <div className="spacer"></div>
      </header>
      <Routes>
        <Route path="/" element={<Navigate to="/chat" replace />} />
        <Route
          path="/chat"
          element={
            <ChatPage
              health={health}
              healthError={healthError}
              onOpenSettings={() => navigate("/settings?tab=model")}
              onRetryHealth={refreshHealth}
            />
          }
        />
        <Route path="/kb" element={<KbPage />} />
        <Route path="/projects" element={<ProjectsPage />} />
        <Route path="/deploy" element={<DeployPage />} />
        <Route path="/settings" element={<SettingsPage onChanged={refreshHealth} />} />
      </Routes>
    </div>
  );
}