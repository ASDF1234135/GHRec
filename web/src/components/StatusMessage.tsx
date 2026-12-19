import type { RecState } from "../hooks/useRecommendations";

export function StatusMessage({ state }: { state: RecState }) {
  let text = "";
  if (state.status === "loading") text = "載入中…";
  else if (state.status === "error") text = state.rateLimited ? "請求太頻繁，請稍後再試" : "暫時無法取得推薦，請稍後再試";
  else if (state.items.length === 0) text = "沒有找到推薦，換幾個 repo 試試";
  return (
    <p className="status" role="status" aria-live="polite">
      {text}
    </p>
  );
}
