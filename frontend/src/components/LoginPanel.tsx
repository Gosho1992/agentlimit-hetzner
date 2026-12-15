import { useState } from "react";
import type { Me } from "../types";

interface Props {
  me: Me | null;
  onLogin: (token: string) => Promise<void>;
  onLogout: () => Promise<void>;
}

export default function LoginPanel({ me, onLogin, onLogout }: Props) {
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);

  if (me?.role === "operator") {
    return (
      <div className="login">
        <span className="role-chip operator">operator</span>
        <button onClick={() => onLogout()}>Log out</button>
      </div>
    );
  }
  return (
    <div className="login">
      <span className="role-chip guest">guest</span>
      <input
        type="password"
        placeholder="ACCESS_TOKEN"
        value={token}
        onChange={(e) => setToken(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            onLogin(token).catch((err) => setError(String(err.message ?? err)));
          }
        }}
      />
      <button
        onClick={() => onLogin(token).catch((err) => setError(String(err.message ?? err)))}
      >
        Log in
      </button>
      {error && <span className="login-error">{error}</span>}
    </div>
  );
}
