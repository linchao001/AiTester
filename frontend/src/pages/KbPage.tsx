import { useEffect, useRef, useState } from "react";

const KB_CONFIG_ENDPOINT = "/api/kb/embed-config";
const KB_TOKEN_ENDPOINT = "/api/kb/embed-token";
const REQUEST_TIMEOUT_MS = 10000;

interface EmbedConfigResponse {
  baseUrl?: string;
  channelId?: string;
}

interface EmbedTokenResponse {
  token?: string;
}

interface EmbedTarget {
  embedUrl: string;
  embedOrigin: string;
  channelId: string;
}

interface HostMessage {
  source?: string;
  type?: string;
  channel_id?: string;
}

// 后端已把上游失败收敛成固定状态码，这里只翻译成用户能看懂的提示，不暴露内部细节。
const ERROR_HINTS: Record<number, string> = {
  403: "当前页面没有访问知识库的权限，请确认页面地址与渠道白名单一致。",
  429: "知识库请求过于频繁，请稍后再试。",
  502: "知识库服务未启动或无法连接，请确认 WeKnora 服务已启动后重试。",
  503: "知识库尚未配置完成，请联系管理员检查服务配置。",
  504: "知识库服务响应超时，请稍后再试。",
};

async function fetchJson<T>(path: string): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    let resp: Response;
    try {
      resp = await fetch(path, {
        method: "GET",
        credentials: "include",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
    } catch (reason) {
      if ((reason as Error).name === "AbortError") {
        throw new Error("知识库服务响应超时，请稍后再试。");
      }
      throw new Error("无法连接 AiTester 后端，请确认后端服务已启动后重试。");
    }
    if (!resp.ok) {
      throw new Error(
        ERROR_HINTS[resp.status] ?? `知识库暂时不可用（HTTP ${resp.status}），请稍后再试。`,
      );
    }
    return (await resp.json()) as T;
  } finally {
    window.clearTimeout(timer);
  }
}

/** 服务地址与渠道均由后端配置下发，前端不再写死。 */
function toEmbedTarget(raw: EmbedConfigResponse): EmbedTarget {
  const baseUrl = (raw.baseUrl ?? "").trim().replace(/\/+$/, "");
  const channelId = (raw.channelId ?? "").trim();
  if (!baseUrl || !channelId) {
    throw new Error("知识库尚未配置，请联系管理员完成 WeKnora 接入配置。");
  }
  let embedOrigin: string;
  try {
    embedOrigin = new URL(baseUrl).origin;
  } catch {
    throw new Error("知识库服务地址无效，请联系管理员检查配置。");
  }
  return {
    embedUrl: `${baseUrl}/embed/${encodeURIComponent(channelId)}`,
    embedOrigin,
    channelId,
  };
}

/**
 * 知识库独立页：配置与令牌都由后端知识库层下发，前端只负责全页承载嵌入页。
 * 长效发布密钥只在后端，浏览器只拿到 ems_ 短效令牌。
 */
export default function KbPage() {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const tokenRef = useRef("");
  const tokenPromiseRef = useRef<Promise<string> | null>(null);
  const [target, setTarget] = useState<EmbedTarget | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  // 先取知识库公开配置（服务地址 + 渠道），再渲染嵌入页。
  useEffect(() => {
    let cancelled = false;
    setTarget(null);
    setError(null);
    fetchJson<EmbedConfigResponse>(KB_CONFIG_ENDPOINT)
      .then((raw) => {
        if (!cancelled) setTarget(toEmbedTarget(raw));
      })
      .catch((reason) => {
        if (!cancelled) setError((reason as Error).message);
      });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  useEffect(() => {
    if (!target) return;
    const iframe = iframeRef.current;
    if (!iframe) return;
    let cancelled = false;

    // iframe 加载事件与 bootstrap_request 可能同时到达：共用同一个取令牌请求，避免重复铸造。
    const getToken = (): Promise<string> => {
      if (tokenRef.current) return Promise.resolve(tokenRef.current);
      if (!tokenPromiseRef.current) {
        tokenPromiseRef.current = fetchJson<EmbedTokenResponse>(KB_TOKEN_ENDPOINT)
          .then((body) => {
            const token = typeof body?.token === "string" ? body.token : "";
            if (!token) throw new Error("知识库返回的令牌无效，请稍后再试。");
            tokenRef.current = token;
            return token;
          })
          .finally(() => {
            tokenPromiseRef.current = null;
          });
      }
      return tokenPromiseRef.current;
    };

    const provideToken = async () => {
      try {
        const token = await getToken();
        if (cancelled) return;
        iframe.contentWindow?.postMessage(
          {
            source: "weknora-host",
            type: "provide_token",
            token,
            channel_id: target.channelId,
          },
          target.embedOrigin,
        );
        setError(null);
      } catch (reason) {
        if (cancelled) return;
        setError((reason as Error).message);
      }
    };

    const onMessage = (event: MessageEvent<HostMessage>) => {
      if (event.source !== iframe.contentWindow) return;
      if (event.origin !== target.embedOrigin) return;
      const data = event.data;
      if (!data || data.source !== "weknora-embed") return;
      if (data.channel_id && data.channel_id !== target.channelId) return;
      if (data.type === "bootstrap_request") void provideToken();
    };

    const onLoad = () => void provideToken();

    window.addEventListener("message", onMessage);
    iframe.addEventListener("load", onLoad);

    return () => {
      cancelled = true;
      window.removeEventListener("message", onMessage);
      iframe.removeEventListener("load", onLoad);
    };
  }, [target, attempt]);

  return (
    <div className="kb-full">
      {target && (
        <iframe
          key={attempt}
          ref={iframeRef}
          className="kb-frame"
          src={target.embedUrl}
          title="知识库"
          allow="clipboard-write"
          sandbox="allow-scripts allow-forms allow-popups allow-modals allow-same-origin"
        />
      )}
      {error && (
        <div className="kb-mask">
          <div className="page-state">
            <span className="big">📚</span>
            <h2>知识库暂时无法连接</h2>
            <p>{error}</p>
            <div className="acts">
              <button
                className="btn-primary"
                onClick={() => {
                  tokenRef.current = "";
                  tokenPromiseRef.current = null;
                  setAttempt((value) => value + 1);
                }}
              >
                重新连接
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
