import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import {
  putKnowledgeConfig,
  type KnowledgeConfigResponse,
} from "../../api/client";

interface KnowledgePaneProps {
  knowledge: KnowledgeConfigResponse;
  saving: boolean;
  onAction: (action: () => Promise<KnowledgeConfigResponse>) => void;
}

export default function KnowledgePane({ knowledge, saving, onAction }: KnowledgePaneProps) {
  const [baseUrl, setBaseUrl] = useState(knowledge.base_url);
  const [channelId, setChannelId] = useState(knowledge.channel_id);
  const [hostOrigin, setHostOrigin] = useState(knowledge.host_origin);
  const [publishToken, setPublishToken] = useState("");
  const [tip, setTip] = useState("");

  const ready = Boolean(knowledge.base_url && knowledge.channel_id && knowledge.has_token);

  function save(e: FormEvent): void {
    e.preventDefault();
    onAction(async () => {
      const next = await putKnowledgeConfig({
        base_url: baseUrl.trim(),
        channel_id: channelId.trim(),
        host_origin: hostOrigin.trim(),
        // 留空 = 保留现有发布密钥（前端永远拿不到明文）
        publish_token: publishToken.trim() || undefined,
      });
      setPublishToken("");
      setTip("配置已保存，下一次调用立即使用新地址，无需重启服务。");
      return next;
    });
  }

  return (
    <div className="set-right kn-page">
      <section className="kn-hero">
        <span className="kn-hero-ico">📚</span>
        <div className="kn-hero-main">
          <div className="kn-hero-title">
            WeKnora 知识库
            <span className={ready ? "kn-pill on" : "kn-pill off"}>
              {ready ? "● 已就绪" : "○ 待补全"}
            </span>
          </div>
          <p className="kn-hero-sub">
            服务地址、渠道与发布密钥由后端知识库层统一管理；发布密钥只留在服务端，
            浏览器只拿短效令牌。
          </p>
        </div>
        <Link className="btn-primary" to="/kb">
          打开知识库 →
        </Link>
      </section>

      <div className="kn-stats">
        <Stat label="服务地址" value={knowledge.base_url} />
        <Stat label="渠道 ID" value={knowledge.channel_id} />
        <Stat label="页面 Origin" value={knowledge.host_origin} />
        <Stat
          label="发布密钥"
          value={knowledge.has_token ? knowledge.token_masked : ""}
        />
      </div>

      <section className="kn-card">
        <div className="kn-card-head">
          <div>
            <h2>接入配置</h2>
            <p>修改后保存即生效：嵌入页位置与令牌交换都以这里的值为准。</p>
          </div>
          <span className="kn-live">保存即生效</span>
        </div>
        <form className="kn-form" onSubmit={save}>
          <div className="kn-field">
            <label htmlFor="kn-base-url">服务地址</label>
            <input
              id="kn-base-url"
              value={baseUrl}
              placeholder="http://10.0.0.8:8080"
              disabled={saving}
              onChange={(e) => setBaseUrl(e.target.value)}
            />
            <p className="kn-help">知识库 REST 根地址，嵌入页与后续接口调用都从这里发起。</p>
          </div>

          <div className="kn-grid">
            <div className="kn-field">
              <label htmlFor="kn-channel">渠道 ID</label>
              <input
                id="kn-channel"
                value={channelId}
                placeholder="bcf00efd-4b68-41ab-…"
                disabled={saving}
                onChange={(e) => setChannelId(e.target.value)}
              />
              <p className="kn-help">对应 WeKnora 中创建的渠道标识。</p>
            </div>
            <div className="kn-field">
              <label htmlFor="kn-origin">页面 Origin</label>
              <input
                id="kn-origin"
                value={hostOrigin}
                placeholder="http://localhost:5173"
                disabled={saving}
                onChange={(e) => setHostOrigin(e.target.value)}
              />
              <p className="kn-help">需与浏览器实际访问地址一致（含端口），否则上游拒绝交换令牌。</p>
            </div>
          </div>

          <div className="kn-field">
            <label htmlFor="kn-token">
              发布密钥
              <span className={knowledge.has_token ? "kn-tag" : "kn-tag miss"}>
                {knowledge.has_token ? `已配置 ${knowledge.token_masked}` : "未配置"}
              </span>
            </label>
            <input
              id="kn-token"
              type="password"
              value={publishToken}
              placeholder={
                knowledge.has_token
                  ? "留空保持不变，需要更换时再输入新密钥"
                  : "必填：用于在服务端交换短效会话令牌"
              }
              disabled={saving}
              onChange={(e) => setPublishToken(e.target.value)}
            />
            <p className="kn-help">只保存到服务端配置文件，不会出现在任何接口响应或页面源码里。</p>
          </div>

          <div className="kn-actions">
            <button className="btn-primary" type="submit" disabled={saving}>
              {saving ? "保存中…" : "保存配置"}
            </button>
            <span className="kn-tip">{tip}</span>
          </div>
        </form>
      </section>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className={value ? "kn-stat ok" : "kn-stat"}>
      <div className="k">
        <span className="dot"></span>
        {label}
      </div>
      <div className="v" title={value || "未配置"}>
        {value || "未配置"}
      </div>
    </div>
  );
}
