import { useEffect, useState } from "react";
import { logout, session } from "../api";
import type { Identity } from "../types";

export function useSession() {
  const [identity, setIdentity] = useState<Identity | null>(null);
  useEffect(() => {
    session().then(setIdentity).catch(() => {}); // requests surface the failure themselves
  }, []);
  const signOut = () => logout().then(setIdentity).catch(() => {});
  return { identity, signOut };
}
