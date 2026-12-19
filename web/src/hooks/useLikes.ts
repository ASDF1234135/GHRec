import { useEffect, useState } from "react";

export const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
export const MAX_LIKES = 100; // matches RecReq.likes max_length in service/app.py
const KEY = "ghrec.likes";

function load(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((s) => typeof s === "string" && REPO_RE.test(s)).slice(0, MAX_LIKES) : [];
  } catch {
    return [];
  }
}

export type AddResult = "ok" | "invalid" | "duplicate" | "full";

export function useLikes() {
  const [likes, setLikes] = useState(load);
  useEffect(() => localStorage.setItem(KEY, JSON.stringify(likes)), [likes]);

  function add(raw: string): AddResult {
    // accept a pasted github.com URL too
    const name = raw.trim().replace(/^https?:\/\/github\.com\//i, "").replace(/\/+$/, "");
    if (!REPO_RE.test(name)) return "invalid";
    if (likes.some((l) => l.toLowerCase() === name.toLowerCase())) return "duplicate";
    if (likes.length >= MAX_LIKES) return "full";
    setLikes([...likes, name]);
    return "ok";
  }

  const remove = (name: string) => setLikes(likes.filter((l) => l !== name));
  return { likes, add, remove };
}
