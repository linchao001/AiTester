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
  const [apiKey, setApiKey] = useState("");
  const [defaultKbIds, setDefaultKbIds] = useState(knowledge.default_kb_ids.join(", "));
  const [embedTip, setEmbedTip] = useState("");
  const [agentTip, setAgentTip] = useState("");

  const embedReady = Boolean(
    knowledge.base_url && knowledge.channel_id && knowledge.has_token,
  );
  const agentReady = Boolean(knowledge.base_url && knowledge.has_api_key);

  function saveEmbed(e: FormEvent): void {
    e.preventDefault();
    onAction(async () => {
      const next = await putKnowledgeConfig({
        base_url: baseUrl.trim(),
        channel_id: channelId.trim(),
        host_origin: hostOrigin.trim(),
        publish_token: publishToken.trim() || undefined,
      });
      setPublishToken("");
      setEmbedTip("已保存，刷新知识库 tab 即可看到变化。");
      return next;
    });
  }

  function saveAgent(e: FormEvent): void {
    e.preventDefault();
    onAction(async () => {
      const kbIds = defaultKbIds
        .split(/[\s,，;；\n]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const next = await putKnowledgeConfig({
        api_key: apiKey.trim() || undefined,
        default_kb_ids: kbIds,
      });
      setApiKey("");
      setDefaultKbIds(next.default_kb_ids.join(", "));
      setAgentTip("已保存，智能体下次查询立即用新配置。");
      return next;
    });
  }

  return (
    <div className="set-right kn-page">
      <section className="kn-hero">
        <span className="kn-hero-ico">📚</span>
        <div className="kn-hero-main">
          <div className="kn-hero-title">WeKnora 知识库</div>
          <p className="kn-hero-sub">
            把团队的知识库接到 AiTester。下面分两块：上面给「知识库页面」用，
            下面给「智能体」用，两边独立配置、互不影响。
          </p>
        </div>
        <Link className="btn-primary" to="/kb">
          打开知识库 →
        </Link>
      </section>

      <div className="kn-stats">
        <Stat label="服务地址" value={knowledge.base_url} />
        <Stat label="渠道 ID" value={knowledge.channel_id} />
        <Stat label="本应用地址" value={knowledge.host_origin} />
        <Stat
          label="嵌入发布密钥"
          value={knowledge.has_token ? knowledge.token_masked : ""}
        />
        <Stat
          label="智能体访问密钥"
          value={knowledge.has_api_key ? knowledge.api_key_masked : ""}
        />
        <Stat label="默认搜索的知识库" value={knowledge.default_kb_ids.join("、")} />
      </div>

      {/* 知识库页面：在 AiTester 内嵌使用 */}
      <section className="kn-card">
        <div className="kn-card-head">
          <div>
            <h2>知识库页面</h2>
            <p>
              把 WeKnora 的网页直接嵌到 AiTester 的「知识库」tab，
              不用切换窗口就能查资料、上传文档、管理知识库。
            </p>
          </div>
          <span className={embedReady ? "kn-pill on" : "kn-pill off"}>
            {embedReady ? "● 已就绪" : "○ 待补全"}
          </span>
        </div>
        <form className="kn-form" onSubmit={saveEmbed}>
          <div className="kn-field">
            <label htmlFor="kn-base-url">服务地址</label>
            <input
              id="kn-base-url"
              value={baseUrl}
              placeholder="http://10.0.0.8:8080"
              disabled={saving}
              onChange={(e) => setBaseUrl(e.target.value)}
            />
            <p className="kn-help">
              你的 WeKnora 服务地址，下面「智能体接入」也用这个地址，改这里两边一起生效。
            </p>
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
              <p className="kn-help">
                在 WeKnora 后台创建一个「嵌入渠道」后会得到这个 ID。
              </p>
            </div>
            <div className="kn-field">
              <label htmlFor="kn-origin">本应用地址</label>
              <input
                id="kn-origin"
                value={hostOrigin}
                placeholder="http://localhost:5173"
                disabled={saving}
                onChange={(e) => setHostOrigin(e.target.value)}
              />
              <p className="kn-help">
                浏览器地址栏里 AiTester 的地址（含端口），WeKnora 会校验它，
                填错会导致知识库页面打不开。
              </p>
            </div>
          </div>

          <div className="kn-field">
            <label htmlFor="kn-token">
              嵌入发布密钥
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
                  : "在 WeKnora 后台创建嵌入渠道时分配"
              }
              disabled={saving}
              onChange={(e) => setPublishToken(e.target.value)}
            />
            <p className="kn-help">
              服务端用它换取访问令牌，密钥本身只保存在服务器，不会传到浏览器。
            </p>
          </div>

          <div className="kn-actions">
            <button className="btn-primary" type="submit" disabled={saving}>
              {saving ? "保存中…" : "保存"}
            </button>
            <span className="kn-tip">{embedTip}</span>
          </div>
        </form>
      </section>

      {/* 智能体接入：让 AI 帮你查知识库 */}
      <section className="kn-card">
        <div className="kn-card-head">
          <div>
            <h2>智能体接入</h2>
            <p>
              配置后用例设计智能体可以自己去知识库查业务规则、字段定义、历史缺陷等，
              不用你手动复制粘贴资料给它。
            </p>
          </div>
          <span className={agentReady ? "kn-pill on" : "kn-pill off"}>
            {agentReady ? "● 已就绪" : "○ 待配置"}
          </span>
        </div>
        <form className="kn-form" onSubmit={saveAgent}>
          <div className="kn-field">
            <label htmlFor="kn-api-key">
              智能体访问密钥（API Key）
              <span className={knowledge.has_api_key ? "kn-tag" : "kn-tag miss"}>
                {knowledge.has_api_key ? `已配置 ${knowledge.api_key_masked}` : "未配置"}
              </span>
            </label>
            <input
              id="kn-api-key"
              type="password"
              value={apiKey}
              placeholder={
                knowledge.has_api_key
                  ? "留空保持不变，需要更换时再输入新密钥"
                  : "在 WeKnora 后台「API Key」里签发"
              }
              disabled={saving}
              onChange={(e) => setApiKey(e.target.value)}
            />
            <p className="kn-help">
              在 WeKnora 后台签发时，建议只开「检索」权限，并限定可访问的知识库范围。
            </p>
          </div>

          <div className="kn-field">
            <label htmlFor="kn-default-kb">默认搜索的知识库</label>
            <input
              id="kn-default-kb"
              value={defaultKbIds}
              placeholder="留空 = 不限制，由智能体自己挑；多个用逗号分隔"
              disabled={saving}
              onChange={(e) => setDefaultKbIds(e.target.value)}
            />
            <p className="kn-help">
              填知识库 ID：在 WeKnora 进入某个知识库后，浏览器地址栏里那段 UUID 就是。
              填上后智能体每次搜索会固定查这几个库，不再每次问你。
            </p>
          </div>

          <div className="kn-actions">
            <button className="btn-primary" type="submit" disabled={saving}>
              {saving ? "保存中…" : "保存"}
            </button>
            <span className="kn-tip">{agentTip}</span>
          </div>
        </form>

        <p className="kn-help" style={{ padding: "0 18px 18px" }}>
          <strong>还差一步：</strong>前往「设置 → 能力配置 → 用例设计智能体」，
          勾选知识库相关的工具，智能体才会真正开始用知识库。
        </p>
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
