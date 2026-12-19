import { useRef } from "react";
import { useImpression } from "../hooks/useImpression";
import type { Item } from "../types";

interface Props {
  item: Item;
  onShow?: (repo: string) => void;
  onOpen?: (repo: string) => void;
}

export function RepoCard({ item, onShow, onOpen }: Props) {
  const ref = useRef<HTMLLIElement>(null);
  useImpression(ref, onShow && (() => onShow(item.repo)));
  return (
    <li ref={ref} className="card">
      <a href={`https://github.com/${item.repo}`} target="_blank" rel="noopener noreferrer" onClick={() => onOpen?.(item.repo)}>
        {item.repo}
      </a>
      <div className="meta">
        <span>分數 {item.score.toFixed(2)}</span>
        {item.sources.map((s) => (
          <span key={s} className="tag">
            {s}
          </span>
        ))}
      </div>
    </li>
  );
}
