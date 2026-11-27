import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  getCapabilities,
  getKnowledgeConfig,
  getMemory,
  getModels,
  putDefault,
  type CapabilityResponse,
  type KnowledgeConfigResponse,
  type MemoryConfigResponse,
  type ModelsResponse,
} from "../api/client";
import AgentPane from "../components/settings/AgentPane";
import KnowledgePane from "../components/settings/KnowledgePane";
import MemoryPane from "../components/settings/MemoryPane";
import ModelPane from "../components/settings/ModelPane";
import ToolPane from "../components/settings/ToolPane";

type SettingsTab = "model" | "agent" | "tool" | "memory" | "knowledge";

const SECTIONS: { id: SettingsTab; icon: string; label: string; desc: string }[] = [
  { id: "model", icon: "🧠", label: "模型设置", desc: "配置提供商 API Key 与可用模型" },
  { id: "agent", icon: "🤖", label: "智能体配置", desc: "为内置智能体指定默认模型与携带工具" },
  { id: "tool", icon: "🛠", label: "工具", desc: "启用或禁用智能体可调用的内置工具" },
  { id: "memory", icon: "🧩", label: "记忆", desc: "记忆底座 Hy Memory：启用、模型与召回参数" },
  { id: "knowledge", icon: "📚", label: "知识库", desc: "WeKnora 服务地址、渠道与发布密钥" },
];

function isTab(value: string | null): value is SettingsTab {
  return (
    value === "model" ||
    value === "agent" ||
    value === "tool" ||
    value === "memory" ||
    value === "knowledge"
  );
}

interface SettingsPageProps {
  onChanged: () => void;
}

export default function SettingsPage({ onChanged }: SettingsPageProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const param = searchParams.get("tab");
  const tab: SettingsTab = isTab(param) ? param : "model";
  const section = SECTIONS.find((s) => s.id === tab) ?? SECTIONS[0];

  const [models, setModels] = useState<ModelsResponse | null>(null);
  const [caps, setCaps] = useState<CapabilityResponse | null>(null);
  const [memory, setMemory] = useState<MemoryConfigResponse | null>(null);
  const [knowledge, setKnowledge] = useState<KnowledgeConfigResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(() => {
    Promise.all([getModels(), getCapabilities(), getMemory(), getKnowledgeConfig()])
      .then(([m, c, mem, kb]) => {
        setModels(m);
        setCaps(c);
        setMemory(mem);
        setKnowledge(kb);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const runModels = useCallback(
    async (action: () => Promise<ModelsResponse>): Promise<void> => {
      if (saving) return;
      setSaving(true);
      setError(null);
      try {
        setModels(await action());
        // 模型停用/清 Key 会让智能体默认模型回落，视图需同步
        setCaps(await getCapabilities());
        onChanged();
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setSaving(false);
      }
    },
    [saving, onChanged],
  );

  const runCaps = useCallback(
    async (action: () => Promise<CapabilityResponse>): Promise<void> => {
      if (saving) return;
      setSaving(true);
      setError(null);
      try {
        setCaps(await action());
        onChanged();
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setSaving(false);
      }
    },
    [saving, onChanged],
  );

  const runMemory = useCallback(
    async (action: () => Promise<MemoryConfigResponse>): Promise<void> => {
      if (saving) return;
      setSaving(true);
      setError(null);
      try {
        setMemory(await action());
        onChanged();
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setSaving(false);
      }
    },
    [saving, onChanged],
  );

  const runKnowledge = useCallback(
    async (action: () => Promise<KnowledgeConfigResponse>): Promise<void> => {
      if (saving) return;
      setSaving(true);
      setError(null);
      try {
        setKnowledge(await action());
        onChanged();
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setSaving(false);
      }
    },
    [saving, onChanged],
  );

  return (
    <div className="set-page">
      <aside className="set-nav">
        <div className="set-nav-title">设置</div>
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
          <span className="def-llm">
            默认 LLM
            <select
              value={models === null ? "" : models.default_uid}
              disabled={models === null || saving}
              onChange={(e) => {
                if (e.target.value !== "") void runModels(() => putDefault(e.target.value));
              }}
            >
              {models === null ? <option value="">加载中…</option> : usableOptions(models)}
            </select>
          </span>
        </div>
        {error !== null && <div className="set-tip err">{error}</div>}
        <div className="set-main-body">
          {models === null || caps === null || memory === null || knowledge === null ? (
            <div className="set-right">
              <p className="mdl-empty">
                {error === null ? "加载中…" : "配置加载失败，请刷新页面重试"}
              </p>
            </div>
          ) : (
            <>
              <div className="set-pane" hidden={tab !== "model"}>
                <ModelPane models={models} saving={saving} onAction={runModels} />
              </div>
              <div className="set-pane" hidden={tab !== "agent"}>
                <AgentPane models={models} caps={caps} saving={saving} onAction={runCaps} />
              </div>
              <div className="set-pane" hidden={tab !== "tool"}>
                <ToolPane caps={caps} saving={saving} onAction={runCaps} />
              </div>
              <div className="set-pane" hidden={tab !== "memory"}>
                <MemoryPane
                  memory={memory}
                  models={models}
                  saving={saving}
                  onAction={runMemory}
                />
              </div>
              <div className="set-pane" hidden={tab !== "knowledge"}>
                <KnowledgePane
                  knowledge={knowledge}
                  saving={saving}
                  onAction={runKnowledge}
                />
              </div>
            </>
          )}
        </div>
      </section>
    </div>
  );
}

function usableOptions(models: ModelsResponse) {
  const options = models.providers.flatMap((p) =>
    p.models
      .filter((m) => m.enabled && p.has_key)
      .map((m) => (
        <option key={`${p.id}/${m.id}`} value={`${p.id}/${m.id}`}>
          {p.name} / {m.name || m.id}
        </option>
      )),
  );
  return options.length > 0 ? options : <option value="">（无可用模型：请先配置 API Key）</option>;
}
