/* 聊天页工作区预览用的轻量 Markdown 渲染与文件格式化。 */

/** 仅转义 & < >（配合轻量 md 渲染的取值域，不做属性级转义）。 */
export function escapeHtml(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

/** UTF-8 字节数。 */
export const utf8Bytes = (s: string): number => new TextEncoder().encode(s).length;

/** 体积可读化（B / KB / MB，一位小数）。 */
export const fmtSize = (b: number): string =>
  b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} KB` : `${(b / 1048576).toFixed(1)} MB`;

/** 毫秒时间戳 → zh-CN 本地串（斜杠换横线）；0/缺省显示「—」。 */
export const fmtDocTime = (ms: number): string =>
  ms ? new Date(ms).toLocaleString("zh-CN", { hour12: false }).replace(/\//g, "-") : "—";

/** 文件图标（目录行由调用方直接给 📁，这里只处理文件名）。 */
export const wsIcon = (name: string): string =>
  /\.(spec\.[tm]s|ts|js|py|java)$/.test(name) ? "📜"
    : /\.md$/.test(name) ? "📝"
      : /\.xlsx?$/.test(name) ? "📊"
        : "📄";

/** href scheme 白名单：带 scheme: 前缀只放行 http/https/mailto，其余（相对路径/锚链接）原样通过。
    中文注释：view 态经 dangerouslySetInnerHTML 挂载本模块产物，javascript:/data: 之类 scheme 可直接成
    为可点击脚本链接；渲染器现转为生产可用，必须在 href 构造处收口。 */
function hrefSafe(u: string): boolean {
  if (u.startsWith("//")) return false; // 协议相对链接会跳出本站，不属于「相对/锚链接」
  const m = /^[A-Za-z][A-Za-z0-9+.-]*:/.exec(u);
  return !m || /^(https?:|mailto:)/i.test(m[0]);
}

/** 行内语法（code/b/i/链接）。scheme 不在白名单的链接降级为纯文本（见 hrefSafe 注释）。 */
function mdInline(t: string): string {
  return t
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/\*([^*]+)\*/g, "<i>$1</i>")
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_all, text: string, url: string) =>
      hrefSafe(url) ? `<a href="${url}" target="_blank" rel="noopener">${text}</a>` : text);
}

/** 轻量 Markdown 渲染（先整体转义再按行组装 HTML 串）。
    输出为 HTML 串，React 侧用 dangerouslySetInnerHTML 挂载。 */
export function mdRender(src: string): string {
  // 整体转义串会进入 mdInline 拼进 href="…"，不转义引号时 URL 里的 " 可截断属性注入事件处理器。
  const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const lines = esc(src || "").split(/\r?\n/);
  const out: string[] = [];
  let i = 0;
  const isBlock = (L: string) => /^(#{1,4}\s|```|&gt;|\s*[-*]\s|\s*\d+\.\s|\||-{3,}\s*$|\*{3,}\s*$)/.test(L);
  while (i < lines.length) {
    const L = lines[i];
    let m: RegExpMatchArray | null;
    if (/^```/.test(L)) {
      const code: string[] = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) { code.push(lines[i]); i++; }
      i++;
      out.push(`<pre><code>${code.join("\n")}</code></pre>`);
      continue;
    }
    if ((m = L.match(/^(#{1,4})\s+(.*)/))) {
      const h = m[1].length;
      out.push(`<h${h}>${mdInline(m[2])}</h${h}>`);
      i++;
      continue;
    }
    if (/^(-{3,}|\*{3,})\s*$/.test(L)) { out.push("<hr>"); i++; continue; }
    if (/^&gt;\s?/.test(L)) {
      const q: string[] = [];
      while (i < lines.length && /^&gt;\s?/.test(lines[i])) { q.push(lines[i].replace(/^&gt;\s?/, "")); i++; }
      out.push(`<blockquote>${mdInline(q.join(" "))}</blockquote>`);
      continue;
    }
    if (/^\s*[-*]\s+/.test(L)) {
      const it: string[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) { it.push(`<li>${mdInline(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`); i++; }
      out.push(`<ul>${it.join("")}</ul>`);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(L)) {
      const it: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) { it.push(`<li>${mdInline(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`); i++; }
      out.push(`<ol>${it.join("")}</ol>`);
      continue;
    }
    if (/^\s*\|/.test(L)) {
      const rows: string[] = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) { rows.push(lines[i]); i++; }
      const cells = (r: string) => r.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
      let html = "<table>";
      rows.forEach((r, ri) => {
        if (ri === 1 && /^[\s|:-]+$/.test(r)) return;
        const tag = ri === 0 ? "th" : "td";
        html += `<tr>${cells(r).map((c) => `<${tag}>${mdInline(c)}</${tag}>`).join("")}</tr>`;
      });
      out.push(`${html}</table>`);
      continue;
    }
    if (/^\s*$/.test(L)) { i++; continue; }
    const p = [L];
    i++;
    while (i < lines.length && !/^\s*$/.test(lines[i]) && !isBlock(lines[i])) { p.push(lines[i]); i++; }
    out.push(`<p>${mdInline(p.join("<br>"))}</p>`);
  }
  return out.join("");
}
