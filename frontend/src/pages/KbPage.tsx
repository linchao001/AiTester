import PageState from "../components/PageState";

/**
 * 知识库入口占位：知识库浏览/编辑/助手已下线，导航仍保留「📚 知识库」这一入口，
 * 点击进入本页说明当前状态。旧版 `/kb` 页面与其 API 已整体移除。
 */
export default function KbPage() {
  return (
    <div className="page state-page">
      <PageState
        icon="📚"
        title="知识库暂未开放"
        desc="知识库的浏览、编辑与助手能力已下线，后续版本会以新的形态重新接入。当前请使用聊天页与项目管理。"
      />
    </div>
  );
}
