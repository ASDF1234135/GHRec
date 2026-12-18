import type { Identity } from "../types";

interface Props {
  identity: Identity | null;
  onLogout: () => void;
}

export function AccountMenu({ identity, onLogout }: Props) {
  if (!identity) return null;
  if (identity.kind === "anon")
    // full-page navigation: the OAuth redirect cannot run inside fetch
    return (
      <a className="btn" href="/api/auth/github/login">
        以 GitHub 登入
      </a>
    );
  return (
    <div className="account">
      <img src={`https://github.com/${identity.login}.png?size=64`} alt="" width={32} height={32} />
      <span>
        {identity.login}
        {identity.stars != null && <small>已納入最近 {identity.stars} 筆 star</small>}
      </span>
      <button className="btn" onClick={onLogout}>
        登出
      </button>
    </div>
  );
}
