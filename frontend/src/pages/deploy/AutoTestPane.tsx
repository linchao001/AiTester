import { useState } from "react";
import PageState from "../../components/PageState";
import { sampleEnvs, sampleRuns } from "./sample";
import type { RunStatus } from "./types";

const STATUS_TEXT: Record<RunStatus, string> = {
  passed: "通过",
  failed: "有失败",
  running: "执行中",
  queued: "排队中",
};

export default function AutoTestPane() {
  const [envId, setEnvId] = useState(sampleEnvs[0]?.id ?? "");

  const totalCases = sampleRuns.reduce((n, r) => n + r.total, 0);
  const passedCases = sampleRuns.reduce((n, r) => n + r.passed, 0);
  const failedCases = sampleRuns.reduce((n, r) => n + r.failed, 0);
  const passRate = totalCases === 0 ? "—" : `${Math.round((passedCases / totalCases) * 100)}%`;

  return (
    <div className="dep-body">
      <div className="dep-stats">
        <div className="dep-stat">
          <span className="k">累计执行用例</span>
          <span className="v">{totalCases}</span>
        </div>
        <div className="dep-stat">
          <span className="k">通过</span>
          <span className="v ok">{passedCases}</span>
        </div>
        <div className="dep-stat">
          <span className="k">失败</span>
          <span className="v fail">{failedCases}</span>
        </div>
        <div className="dep-stat">
          <span className="k">通过率</span>
          <span className="v">{passRate}</span>
        </div>
      </div>

      <div className="dep-toolbar">
        <label className="dep-field">
          执行环境
          <select value={envId} onChange={(e) => setEnvId(e.target.value)}>
            {sampleEnvs.map((e) => (
              <option key={e.id} value={e.id}>
                {e.name} · {e.version}
              </option>
            ))}
          </select>
        </label>
        <label className="dep-field">
          用例集
          <select defaultValue="login">
            <option value="login">登录与权限</option>
            <option value="order">订单主流程</option>
            <option value="device">设备接入冒烟</option>
          </select>
        </label>
        <div className="spacer" />
        <button className="mini-btn" disabled title="后端接口待接入">
          查看报告
        </button>
        <button className="btn-primary" disabled title="后端接口待接入">
          ▶ 开始执行
        </button>
      </div>

      {sampleRuns.length === 0 ? (
        <PageState
          icon="🧪"
          title="还没有执行记录"
          desc="选择环境与用例集后开始执行，结果会在这里按批次展示通过数、失败数与耗时。"
        />
      ) : (
        <div className="p-table">
          <table>
            <thead>
              <tr>
                <th style={{ width: 110 }}>批次</th>
                <th style={{ width: 130 }}>环境</th>
                <th>用例集</th>
                <th style={{ width: 80 }}>用例数</th>
                <th style={{ width: 80 }}>通过</th>
                <th style={{ width: 80 }}>失败</th>
                <th style={{ width: 100 }}>耗时</th>
                <th style={{ width: 150 }}>开始时间</th>
                <th style={{ width: 100 }}>状态</th>
              </tr>
            </thead>
            <tbody>
              {sampleRuns.map((r) => (
                <tr key={r.id}>
                  <td className="mono">{r.id}</td>
                  <td>{r.env}</td>
                  <td>{r.suite}</td>
                  <td>{r.total}</td>
                  <td>{r.passed}</td>
                  <td>{r.failed}</td>
                  <td>{r.duration}</td>
                  <td className="dep-muted">{r.started}</td>
                  <td>
                    <span className={`dep-badge ${r.status}`}>{STATUS_TEXT[r.status]}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <p className="dep-tip">
        自动化测试在选定环境与用例集上触发执行，并按批次留存通过/失败统计与耗时。
        当前为前端骨架，执行与报告能力待后端接口接入。
      </p>
    </div>
  );
}
