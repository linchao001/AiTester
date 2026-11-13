import { useState } from "react";
import type { PendingAskCall } from "../../api/client";

interface Props {
  ask: PendingAskCall;
  /** 已答的痕迹态：null 表示还没答（问答卡落痕后 decision 恒为 "answer"）。 */
  decided: "answer" | null;
  /** 队列里排在后面的未答项：只给「排队中」，不给按钮——与授权卡同一套逐条语义。 */
  queued: boolean;
  busy: boolean;
  onAnswer: (answers: Record<string, string>) => void;
}

/** 问答卡（原型没有这个状态，属新增）：澄清子图把「实在做不了主的问题」报给用户裁决。
 *  形态复用草案卡 .kb-draft 那族内嵌在气泡里——走的是同一条等待通道，视觉上不该长成另一个东西。 */
export default function AskCard(p: Props) {
  // 预填默认表述：default 本就是「跳过时写进正文的那句话」，预填让它成为看得见、可改的选择
  const [answers, setAnswers] = useState<Record<string, string>>(
    () => Object.fromEntries(p.ask.questions.map((q) => [q.id, q.default])));
  // 态标只在头部一处（授权卡同款收口）：pending「⏳ 等待作答」/ queued「排队中」/ 已答 ✓
  const stateLabel = p.decided !== null ? "✓ 已作答"
    : p.queued ? "排队中"
      : "⏳ 等待作答";
  const locked = p.decided !== null || p.queued || p.busy;
  // 空作答交不出去：后端只认非空 dict，空值等于让模型读一句「」。预填的默认表述也算答过。
  const blank = p.ask.questions.filter((q) => !(answers[q.id] ?? "").trim()).length;

  return (
    // 已答痕迹沿用草案卡 done 的绿：同一句「这一步过去了」的视觉口径，不新造色值
    <div className={`kb-draft${p.decided !== null ? " done" : ""}`}>
      <div className="d-head">
        <span className="d-op">澄清提问</span>
        <span>{p.ask.title}</span>
        <div className="spacer" />
        <span className="d-state">{stateLabel}</span>
      </div>
      {/* 逐题一框：问题正文在上，输入框在下；默认表述只作 placeholder 的兜底提示，值已在框里 */}
      {p.ask.questions.map((q) => (
        <div className="d-sum" key={q.id}>
          <div>{q.question}</div>
          <textarea className="ask-input" rows={2} value={answers[q.id] ?? ""}
            placeholder={q.default ? `默认：${q.default}` : "请作答"}
            disabled={locked}
            onChange={(e) => setAnswers((prev) => ({ ...prev, [q.id]: e.target.value }))} />
        </div>
      ))}
      <div className="d-acts">
        {p.decided === null && !p.queued && (
          <button className="ws-btn main" disabled={locked || blank > 0}
            title={p.busy ? "续跑中，请稍候"
              : blank > 0 ? "还有没作答的问题：默认表述也算答案" : "提交作答后模型继续澄清"}
            onClick={() => p.onAnswer(Object.fromEntries(
              p.ask.questions.map((q) => [q.id, (answers[q.id] ?? "").trim()])))}>✓ 提交作答</button>
        )}
        <div className="spacer" />
        <span className="d-state">{p.ask.questions.length} 个问题</span>
      </div>
    </div>
  );
}
