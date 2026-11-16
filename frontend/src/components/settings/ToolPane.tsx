import { useRef, useState, type MouseEvent } from "react";
import { putToolEnabled, type CapabilityResponse, type ToolInfo } from "../../api/client";

interface ToolPaneProps {
  caps: CapabilityResponse;
  saving: boolean;
  onAction: (action: () => Promise<CapabilityResponse>) => void;
}

interface HoverInfo {
  text: string;
  top: number;
  left: number;
  width: number;
  above: boolean;
}

/** line-clamp 下各浏览器 scrollHeight 语义不一致，这里同步解除截断量一次全高再还原。 */
function isClamped(el: HTMLElement): boolean {
  const { display, webkitLineClamp, minHeight } = el.style;
  const clampedHeight = el.clientHeight;
  el.style.display = "block";
  el.style.webkitLineClamp = "unset";
  el.style.minHeight = "0";
  const fullHeight = el.scrollHeight;
  el.style.display = display;
  el.style.webkitLineClamp = webkitLineClamp;
  el.style.minHeight = minHeight;
  return fullHeight > clampedHeight + 1;
}

function ToolCard({
  tool,
  saving,
  onToggle,
  onHover,
  onLeave,
}: {
  tool: ToolInfo;
  saving: boolean;
  onToggle: (tool: ToolInfo) => void;
  onHover: (e: MouseEvent<HTMLDivElement>, tool: ToolInfo) => void;
  onLeave: () => void;
}) {
  const descRef = useRef<HTMLParagraphElement>(null);

  function enter(e: MouseEvent<HTMLDivElement>): void {
    const el = descRef.current;
    if (el !== null && isClamped(el)) onHover(e, tool);
  }

  return (
    <div
      className={tool.available ? "tool-card" : "tool-card dis"}
      onMouseEnter={enter}
      onMouseLeave={onLeave}
    >
      <div className="tool-card-head">
        <span className="tool-card-icon">{tool.icon}</span>
        <span className="tool-card-name">{tool.label}</span>
        <div className="spacer"></div>
        {tool.available ? (
          <span className={tool.enabled ? "t-state on" : "t-state off"}>
            {tool.enabled ? "● 已启用" : "○ 已禁用"}
          </span>
        ) : (
          <span className="t-state off" title={tool.unavailable_reason ?? ""}>
            ⚠ 不可用
          </span>
        )}
      </div>
      <p ref={descRef} className="tool-card-desc">
        {tool.desc}
      </p>
      <div className="tool-card-foot">
        <span className="cap-tag">{tool.os}</span>
        {!tool.available && (
          <span className="tool-card-note warn">不可用：{tool.unavailable_reason}</span>
        )}
        <button
          className={tool.enabled ? "mini-btn danger" : "mini-btn"}
          disabled={saving || !tool.available}
          title={tool.available ? undefined : (tool.unavailable_reason ?? "")}
          onClick={() => onToggle(tool)}
        >
          {tool.enabled ? "禁用" : "启用"}
        </button>
      </div>
    </div>
  );
}

export default function ToolPane({ caps, saving, onAction }: ToolPaneProps) {
  const [tip, setTip] = useState("");
  const [hover, setHover] = useState<HoverInfo | null>(null);
  const enabledCount = caps.tools.filter((t) => t.enabled).length;
  const unavailable = caps.tools.filter((t) => !t.available).length;

  const groups: { name: string; tools: ToolInfo[] }[] = [];
  caps.tools.forEach((t) => {
    const last = groups[groups.length - 1];
    if (last !== undefined && last.name === t.group) last.tools.push(t);
    else groups.push({ name: t.group, tools: [t] });
  });

  function showHover(e: MouseEvent<HTMLDivElement>, tool: ToolInfo): void {
    const rect = e.currentTarget.getBoundingClientRect();
    const above = rect.bottom + 140 > window.innerHeight;
    setHover({
      text: tool.desc,
      top: above ? rect.top - 10 : rect.bottom + 10,
      left: rect.left,
      width: rect.width,
      above,
    });
  }

  function toggle(tool: ToolInfo): void {
    if (!tool.enabled) {
      onAction(async () => {
        setTip(`已启用 ${tool.label}，可在「智能体配置」里勾选携带。`);
        return putToolEnabled(tool.id, true);
      });
      return;
    }
    const holders = caps.agents.filter((a) => a.tool_ids.includes(tool.id)).map((a) => a.name);
    const message = `禁用「${tool.label}」工具？\n\n将从 ${holders.length} 个智能体摘掉该工具：${holders.join("、") || "无"}`;
    if (!window.confirm(message)) return;
    onAction(async () => {
      setTip(`已禁用 ${tool.label}，相关智能体不再具备该能力。`);
      return putToolEnabled(tool.id, false);
    });
  }

  return (
    <div className="set-right tool-page" onScroll={() => setHover(null)}>
      <div className="sec-title">
        内置工具 <span className="num">{enabledCount}/{caps.tools.length}</span>{" "}
        <span className="m-sub">
          禁用后，所有智能体都不会再调用该工具
          {unavailable > 0 && `；另有 ${unavailable} 个工具在本机不可用，只能保持禁用`}
        </span>
      </div>
      {groups.map((g) => (
        <section key={g.name} className="tool-group">
          <h3 className="tool-group-title">
            🧩 {g.name} <span className="num">{g.tools.length}</span>
          </h3>
          <div className="tool-grid">
            {g.tools.map((t) => (
              <ToolCard
                key={t.id}
                tool={t}
                saving={saving}
                onToggle={toggle}
                onHover={showHover}
                onLeave={() => setHover(null)}
              />
            ))}
          </div>
        </section>
      ))}
      <div className="set-tip">{tip}</div>
      {hover !== null && (
        <div
          className="tool-float"
          style={{
            top: hover.top,
            left: hover.left,
            width: Math.min(hover.width, 460),
            transform: hover.above ? "translateY(-100%)" : undefined,
          }}
        >
          {hover.text}
        </div>
      )}
    </div>
  );
}
