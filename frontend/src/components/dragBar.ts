/** 原型 :1652-1660 dragBar 的 hook 化：mousedown → document mousemove → mouseup，卸载即清理。
    聊天页工作区与项目页目录树共用。 */
export function bindDragBar(el: HTMLElement, onMove: (ev: MouseEvent) => void): () => void {
  let detachMove: (() => void) | null = null;
  const down = (e: MouseEvent) => {
    e.preventDefault();
    el.classList.add("dragging");
    const move = (ev: MouseEvent) => onMove(ev);
    const up = () => {
      el.classList.remove("dragging");
      detachMove?.();
      detachMove = null;
      document.body.style.userSelect = "";
    };
    document.body.style.userSelect = "none";
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
    detachMove = () => { document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up); };
  };
  el.addEventListener("mousedown", down);
  return () => { el.removeEventListener("mousedown", down); detachMove?.(); document.body.style.userSelect = ""; };
}
