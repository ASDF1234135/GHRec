export interface Item {
  repo: string;
  score: number;
  sources: string[];
}

export interface Identity {
  kind: "anon" | "github";
  login?: string;
  stars?: number;
}

export interface RecResponse {
  items: Item[];
  request_id?: string; // /trending does not return one yet
}
