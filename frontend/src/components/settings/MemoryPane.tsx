import { useState, type FormEvent } from "react";
import {
  postMemoryReload,
  putMemoryEmbedding,
  putMemoryEnabled,
  putMemoryLlm,
  putMemoryMode,
  putMemoryRecall,
  putMemoryWrite,
  type MemoryConfigResponse,
  type ModelsResponse,
} from "../../api/client";

interface MemoryPaneProps {
  memory: MemoryConfigResponse;
  models: ModelsResponse;
  saving: boolean;
  onAction: (action: () => Promise<MemoryConfigResponse>) => void;
}

const STATE_LABEL: Record<string, string> = {
  disabled: "未启用",
  idle: "已启用 · 待启动",
  starting: "启动中…",
  ready: "运行中",
  failed: "启动失败",
};

const MODE_LABEL: Record<string, string> = {
  lite: "lite · 纯向量",
  pro: "pro · 事实抽取",
  ultra: "ultra · 认知层",
};

const MODE_ORDER = ["lite", "pro", "ultra"];

export default function MemoryPane({ memory, models, saving, onAction }: MemoryPaneProps) {
  const [llmApiKey, setLlmApiKey] = useState("");
  const [llmUid, setLlmUid] = useState(memory.llm.uid);
  const [embeddingApiKey, setEmbeddingApiKey] = useState("");
  // Embedding 三项是本地草稿：逐键 PUT 会每敲一个字就重建一次记忆服务
  const [embedBaseUrl, setEmbedBaseUrl] = useState(memory.embedding.base_url);
  const [embedModel, setEmbedModel] = useState(memory.embedding.model);
  const [embedDims, setEmbedDims] = useState(String(memory.embedding.dimensions));
  const [recallLimit, setRecallLimit] = useState(String(memory.recall.limit));
  const [minScore, setMinScore] = useState(String(memory.recall.min_score));
  const [tip, setTip] = useState("");

  const state = memory.runtime.state;
  const busy = saving || state === "starting";

  function toggleEnabled(): void {
    if (!memory.enabled) {
      onAction(async () => {
        setTip("已启用记忆：服务在后台启动，就绪后下一轮对话开始注入相关记忆。");
        return putMemoryEnabled(true);
      });
      return;
    }
    if (!window.confirm("关闭记忆层？\n\n已写入的记忆保留在 ~/.AiTester/mem，重新开启可继续使用；期间对话不再召回或写入记忆。")) {
      return;
    }
    onAction(async () => {
      setTip("已关闭记忆层，对话不受影响，只是不再召回与写入记忆。");
      return putMemoryEnabled(false);
    });
  }

  function pickMode(mode: string): void {
    if (mode === memory.mode) return;
    const note = memory.mode_notes[mode] ?? "";
    if (!window.confirm(`切换到 ${mode}？\n\n${note}\n\n切换会重建记忆服务，已在库里的记忆不受影响。`)) {
      return;
    }
    onAction(async () => {
      setTip(`已切换到 ${mode}，记忆服务正在重建。`);
      return putMemoryMode(mode);
    });
  }

  function saveLlm(e: FormEvent): void {
    e.preventDefault();
    onAction(async () => {
      const next = await putMemoryLlm({
        uid: llmUid,
        api_key: llmApiKey.trim() || undefined,
      });
      setLlmApiKey("");
      setTip("抽取模型已保存，记忆服务正在重建。");
      return next;
    });
  }

  function saveEmbedding(e: FormEvent): void {
    e.preventDefault();
    const dims = Number(embedDims);
    if (!Number.isInteger(dims) || dims < 64 || dims > 4096) {
      setTip("Embedding 维度应在 64–4096 之间。");
      return;
    }
    onAction(async () => {
      const next = await putMemoryEmbedding({
        api_key: embeddingApiKey.trim() || undefined,
        base_url: embedBaseUrl.trim(),
        model: embedModel.trim(),
        dimensions: dims,
      });
      setEmbeddingApiKey("");
      setTip("Embedding 已保存，记忆服务正在重建。");
      return next;
    });
  }

  function saveRecall(e: FormEvent): void {
    e.preventDefault();
    const limit = Number(recallLimit);
    const score = Number(minScore);
    if (!Number.isFinite(limit) || limit < 1 || limit > 50) {
      setTip("召回条数应在 1–50 之间。");
      return;
    }
    if (!Number.isFinite(score) || score < 0 || score > 1) {
      setTip("最低相关度应在 0–1 之间。");
      return;
    }
    onAction(async () => {
      setTip("召回参数已保存，下一轮对话立即生效。");
      return putMemoryRecall(Math.round(limit), score);
    });
  }

  return (
    <div className="set-right">
      {/* 启用与运行态 */}
      <section className="mem-block">
        <div className="mem-head">
          <span className="mem-title">🪢 记忆层</span>
          <span className={memory.enabled ? "t-state on" : "t-state off"}>
            {memory.enabled ? "● 已启用" : "○ 未启用"}
          </span>
          <span className={`mem-badge st-${state}`}>{STATE_LABEL[state] ?? state}</span>
          <div className="spacer"></div>
          <button
            className={memory.enabled ? "mini-btn danger" : "mini-btn"}
            disabled={saving}
            onClick={toggleEnabled}
          >
            {memory.enabled ? "关闭记忆" : "启用记忆"}
          </button>
        </div>
        <p className="mem-desc">
          记忆库与项目无关，统一落在 <code>{memory.runtime.root}</code>，跨项目共享一份；
          项目只作标签。开启后每轮对话按需召回相关记忆注入上下文，并在回合结束时后台写入。
        </p>
        {state === "failed" && memory.runtime.error !== "" && (
          <p className="mem-err">启动失败：{memory.runtime.error}</p>
        )}
        <div className="mem-actions">
          <button
            className="mini-btn"
            disabled={busy || !memory.enabled}
            onClick={() =>
              onAction(async () => {
                setTip("正在重建记忆服务…");
                return postMemoryReload();
              })
            }
          >
            重建记忆服务
          </button>
          <span className="mem-hint">换过模型或维度后需要重建；旧向量会失去可比性。</span>
        </div>
      </section>

      {/* 处理模式 */}
      <section className="mem-block">
        <div className="mem-head">
          <span className="mem-title">处理模式</span>
        </div>
        <div className="mem-modes">
          {MODE_ORDER.map((mode) => (
            <button
              key={mode}
              className={mode === memory.mode ? "mem-mode on" : "mem-mode"}
              disabled={saving}
              onClick={() => pickMode(mode)}
            >
              <span className="mem-mode-name">{MODE_LABEL[mode] ?? mode}</span>
              <span className="mem-mode-note">{memory.mode_notes[mode] ?? ""}</span>
            </button>
          ))}
        </div>
      </section>

      {/* 抽取模型 */}
      <section className="mem-block">
        <div className="mem-head">
          <span className="mem-title">抽取模型（LLM）</span>
          <span className="m-sub">lite 模式不调用；pro/ultra 用它把对话提炼成事实</span>
        </div>
        <form className="mem-form" onSubmit={saveLlm}>
          <label className="mem-row">
            <span>模型</span>
            <select
              value={llmUid}
              disabled={saving}
              onChange={(e) => setLlmUid(e.target.value)}
            >
              <option value="">跟随全局默认</option>
              {usableModelOptions(models)}
            </select>
          </label>
          <label className="mem-row">
            <span>API Key</span>
            <input
              type="password"
              value={llmApiKey}
              placeholder={
                memory.llm.has_key
                  ? `已配置 ${memory.llm.key_masked}，留空不改`
                  : "留空则复用所选模型的 Key"
              }
              disabled={saving}
              onChange={(e) => setLlmApiKey(e.target.value)}
            />
          </label>
          <div className="mem-row">
            <span></span>
            <button className="mini-btn" type="submit" disabled={saving}>
              保存抽取模型
            </button>
          </div>
        </form>
      </section>

      {/* Embedding */}
      <section className="mem-block">
        <div className="mem-head">
          <span className="mem-title">向量模型（Embedding）</span>
          <span className="m-sub">记忆检索的地基；默认复用 DashScope Embedding 配置</span>
        </div>
        <form className="mem-form" onSubmit={saveEmbedding}>
          <label className="mem-row">
            <span>服务地址</span>
            <input
              value={embedBaseUrl}
              disabled={saving}
              onChange={(e) => setEmbedBaseUrl(e.target.value)}
            />
          </label>
          <label className="mem-row">
            <span>模型</span>
            <input
              value={embedModel}
              disabled={saving}
              onChange={(e) => setEmbedModel(e.target.value)}
            />
          </label>
          <label className="mem-row">
            <span>维度</span>
            <input
              type="number"
              value={embedDims}
              disabled={saving}
              onChange={(e) => setEmbedDims(e.target.value)}
            />
          </label>
          <label className="mem-row">
            <span>API Key</span>
            <input
              type="password"
              value={embeddingApiKey}
              placeholder={
                memory.embedding.has_key
                  ? `已配置 ${memory.embedding.key_masked}，留空不改`
                  : "必填：没有它记忆无法向量化"
              }
              disabled={saving}
              onChange={(e) => setEmbeddingApiKey(e.target.value)}
            />
          </label>
          <div className="mem-row">
            <span></span>
            <button className="mini-btn" type="submit" disabled={saving}>
              保存向量模型
            </button>
          </div>
        </form>
      </section>

      {/* 召回与写入 */}
      <section className="mem-block">
        <div className="mem-head">
          <span className="mem-title">召回与写入</span>
        </div>
        <form className="mem-form" onSubmit={saveRecall}>
          <label className="mem-row">
            <span>召回条数</span>
            <input
              type="number"
              min={1}
              max={50}
              value={recallLimit}
              disabled={saving}
              onChange={(e) => setRecallLimit(e.target.value)}
            />
          </label>
          <label className="mem-row">
            <span>最低相关度</span>
            <input
              type="number"
              step="0.05"
              min={0}
              max={1}
              value={minScore}
              disabled={saving}
              onChange={(e) => setMinScore(e.target.value)}
            />
          </label>
          <label className="mem-row">
            <span>回合写入</span>
            <span className="mem-inline">
              <input
                type="checkbox"
                checked={memory.write.enabled}
                disabled={saving}
                onChange={(e) =>
                  onAction(() => putMemoryWrite(e.target.checked))
                }
              />
              回答结束后把这一轮问答交给记忆库抽取
            </span>
          </label>
          <div className="mem-row">
            <span></span>
            <button className="mini-btn" type="submit" disabled={saving}>
              保存召回参数
            </button>
          </div>
        </form>
      </section>

      <div className="set-tip">{tip}</div>
    </div>
  );
}

function usableModelOptions(models: ModelsResponse) {
  const options = models.providers.flatMap((p) =>
    p.models
      .filter((m) => m.enabled && p.has_key)
      .map((m) => (
        <option key={`${p.id}/${m.id}`} value={`${p.id}/${m.id}`}>
          {p.name} / {m.name || m.id}
        </option>
      )),
  );
  return options;
}
