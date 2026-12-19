import { useEffect, useReducer } from "react";
import { RateLimitError, recommend, trending } from "../api";
import type { Item } from "../types";

export type RecState =
  | { status: "loading" }
  | { status: "success"; items: Item[]; requestId?: string }
  | { status: "error"; rateLimited: boolean };

type Action = RecState;
const reducer = (_: RecState, a: Action): RecState => a;

const DEBOUNCE_MS = 400;

/** No likes and no GitHub stars -> trending; otherwise personalized (the server merges stars into the history). Re-fetches (debounced) when the inputs change; stale responses are aborted. */
export function useRecommendations(likes: string[], hasStars = false): RecState {
  const [state, dispatch] = useReducer(reducer, { status: "loading" });
  const personalized = likes.length > 0 || hasStars;
  const key = `${personalized}:${likes.join("\n")}`;

  useEffect(() => {
    dispatch({ status: "loading" });
    const ctl = new AbortController();
    const timer = setTimeout(() => {
      (personalized ? recommend(likes, ctl.signal) : trending(ctl.signal))
        .then((r) => dispatch({ status: "success", items: r.items, requestId: r.request_id }))
        .catch((e) => {
          if (!ctl.signal.aborted) dispatch({ status: "error", rateLimited: e instanceof RateLimitError });
        });
    }, DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      ctl.abort();
    };
  }, [key]); // `key` is the stable identity of `likes`; depending on the array itself would refetch every render

  return state;
}
