import { sendFeedback } from "./api";
import { AccountMenu } from "./components/AccountMenu";
import { LikesInput } from "./components/LikesInput";
import { RepoCard } from "./components/RepoCard";
import { StatusMessage } from "./components/StatusMessage";
import { useLikes } from "./hooks/useLikes";
import { useRecommendations } from "./hooks/useRecommendations";
import { useSession } from "./hooks/useSession";

export function App() {
  const { identity, signOut } = useSession();
  const { likes, add, remove } = useLikes();
  const hasStars = (identity?.stars ?? 0) > 0;
  const rec = useRecommendations(likes, hasStars);

  const requestId = rec.status === "success" ? rec.requestId : undefined;
  // /trending has no request_id yet, so no feedback is sent for it
  const onShow = requestId ? (repo: string) => sendFeedback("impression", requestId, repo) : undefined;
  const onOpen = requestId ? (repo: string) => sendFeedback("click", requestId, repo) : undefined;

  return (
    <div className="page">
      <header>
        <h1>GitHub Repo 推薦</h1>
        <AccountMenu identity={identity} onLogout={signOut} />
      </header>
      <main>
        <LikesInput likes={likes} onAdd={add} onRemove={remove} />
        <h2>{likes.length || hasStars ? "為你推薦" : "近期趨勢"}</h2>
        <StatusMessage state={rec} />
        {rec.status === "success" && (
          <ul className="grid">
            {rec.items.map((it) => (
              <RepoCard key={`${requestId}:${it.repo}`} item={it} onShow={onShow} onOpen={onOpen} />
            ))}
          </ul>
        )}
      </main>
    </div>
  );
}
