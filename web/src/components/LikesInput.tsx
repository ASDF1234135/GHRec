import { useState, type FormEvent } from "react";
import type { AddResult } from "../hooks/useLikes";
import { RepoChip } from "./RepoChip";

interface Props {
  likes: string[];
  onAdd: (raw: string) => AddResult;
  onRemove: (name: string) => void;
}

const MESSAGES: Record<Exclude<AddResult, "ok">, string> = {
  invalid: "格式需為 owner/name，例如 facebook/react",
  duplicate: "已經加過了",
  full: "最多 100 個",
};

export function LikesInput({ likes, onAdd, onRemove }: Props) {
  const [text, setText] = useState("");
  const [error, setError] = useState("");

  function submit(e: FormEvent) {
    e.preventDefault();
    const r = onAdd(text);
    setError(r === "ok" ? "" : MESSAGES[r]);
    if (r === "ok") setText("");
  }

  return (
    <section>
      <form onSubmit={submit} className="likes-form">
        <label htmlFor="repo">你喜歡的 repo</label>
        <div className="row">
          <input
            id="repo"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="owner/name"
            autoComplete="off"
            aria-describedby="repo-error"
          />
          <button className="btn primary" type="submit">
            加入
          </button>
        </div>
        <p id="repo-error" className="error" role="alert">
          {error}
        </p>
      </form>
      {likes.length > 0 && (
        <ul className="chips">
          {likes.map((l) => (
            <RepoChip key={l} name={l} onRemove={onRemove} />
          ))}
        </ul>
      )}
    </section>
  );
}
