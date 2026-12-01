import { useEffect, useRef, useState } from "react";

/* 日志读取的公共实现：执行日志与部署日志共用同一套增量拉取与查看窗口。
   大输出（pytest 全量输出、安装过程）下这几条是硬约束，缺一条就会让页面卡死：
   1. 只把「尾窗」交给 React 渲染——全文累积在 ref 里，渲染量恒定，不再随日志增长；
   2. 若某次增量本身就超过尾窗，直接截断到尾部，绝不把超长文本塞进 DOM；
   3. 轮询用 setTimeout 串行续排，请求未返回就不排下一个，慢请求不会堆积；
   4. 沿用原有「仅在底部时跟随」的滚动策略，往上翻阅时不把用户拉回底部。 */

export const LOG_VIEW_TAIL = 200_000;

export interface LogResponse {
  log: string;
  next_offset: number;
  status: string;
  error: string;
}

export interface LogStreamOptions<R extends LogResponse> {
  id: string;
  /** 首次拉取传 0；之后传入上次的 next_offset */
  fetchLog: (offset: number) => Promise<R>;
  /** 达终态就停轮询（默认仍在跑） */
  isActive: (status: string) => boolean;
  /** 每次响应后的附带状态同步（exit_code / report_path 之类） */
  onResponse?: (res: R) => void;
  intervalMs?: number;
}

/** 只保留最后 max 个字符：渲染量与日志总量解耦。 */
export function tailOf(text: string, max = LOG_VIEW_TAIL): string {
  return text.length <= max ? text : text.slice(text.length - max);
}

export function useLogStream<R extends LogResponse>({
  id, fetchLog, isActive, onResponse, intervalMs = 1000,
}: LogStreamOptions<R>) {
  const [view, setView] = useState("");
  const [status, setStatus] = useState("running");
  const [error, setError] = useState("");
  /** 窗口之外还有更早的日志（界面提示用，不参与渲染） */
  const [truncated, setTruncated] = useState(false);

  const fullRef = useRef("");
  const offsetRef = useRef(0);
  const cancelledRef = useRef(false);
  const timerRef = useRef<number>();
  const activeRef = useRef(isActive);
  const fetchRef = useRef(fetchLog);
  const metaRef = useRef(onResponse);

  activeRef.current = isActive;
  fetchRef.current = fetchLog;
  metaRef.current = onResponse;

  useEffect(() => {
    cancelledRef.current = false;
    fullRef.current = "";
    offsetRef.current = 0;
    setView("");
    setTruncated(false);

    function schedule() {
      window.clearTimeout(timerRef.current);
      // 串行续排：上一次返回后才排下一次，慢响应不会堆成并发风暴
      timerRef.current = window.setTimeout(() => { void pull(); }, intervalMs);
    }

    async function pull() {
      if (cancelledRef.current) return;
      try {
        const res = await fetchRef.current(offsetRef.current);
        if (cancelledRef.current) return;
        offsetRef.current = res.next_offset;
        if (res.log) {
          fullRef.current = tailOf(fullRef.current + res.log);
          setView(fullRef.current);
          // next_offset 是服务端累计字符数：比本地窗口长就说明有更早的行被折叠了
          setTruncated(res.next_offset > fullRef.current.length);
        }
        setStatus(res.status);
        setError(res.error);
        metaRef.current?.(res);
        if (activeRef.current(res.status)) schedule();
      } catch (err) {
        if (cancelledRef.current) return;
        setError(err instanceof Error ? err.message : String(err));
        // 网络抖动不该让日志永久停在半截：继续排下一次
        schedule();
      }
    }

    void pull();
    return () => {
      cancelledRef.current = true;
      window.clearTimeout(timerRef.current);
    };
  }, [id, intervalMs]);

  return { view, status, error, truncated };
}

/** 日志窗口的滚动跟随：只有原本停在底部才跟随新内容。 */
export function useStickToBottom(text: string) {
  const preRef = useRef<HTMLPreElement>(null);
  const [stick, setStick] = useState(true);

  useEffect(() => {
    const pre = preRef.current;
    if (pre && stick) pre.scrollTop = pre.scrollHeight;
  }, [text, stick]);

  function onScroll() {
    const pre = preRef.current;
    if (!pre) return;
    setStick(pre.scrollHeight - pre.scrollTop - pre.clientHeight < 32);
  }

  function jumpToLatest() {
    const pre = preRef.current;
    if (pre) pre.scrollTop = pre.scrollHeight;
    setStick(true);
  }

  return { preRef, stick, onScroll, jumpToLatest };
}
