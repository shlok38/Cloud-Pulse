import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api.js";
import { useAuth } from "../auth/AuthContext.jsx";
import AuthLayout from "./AuthLayout.jsx";

export default function ResetPassword() {
  const [params] = useSearchParams();
  const token = params.get("token") || "";
  const { setUser } = useAuth();
  const navigate = useNavigate();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function submit(e) {
    e.preventDefault();
    setError(null);
    if (password.length < 8) {
      setError("Use at least 8 characters, with a letter and a number.");
      return;
    }
    if (password !== confirm) {
      setError("The two passwords don't match.");
      return;
    }
    setBusy(true);
    try {
      const res = await api.resetPassword(token, password);
      setUser(res.user);
      navigate("/app", { replace: true });
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  if (!token) {
    return (
      <AuthLayout title="Reset link missing" footer={<Link to="/forgot-password">Ask for a new link</Link>}>
        <div className="alert alert-error">This page needs the link from the password-reset email.</div>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      title="Choose a new password"
      subtitle="After saving, you'll be signed in and your other sessions will be signed out."
      footer={<>Link expired? <Link to="/forgot-password">Ask for a new one</Link></>}
    >
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      <form className="form" onSubmit={submit} noValidate>
        <label className="field">
          <span>New password</span>
          <div className="input-with-action">
            <input type={show ? "text" : "password"} autoComplete="new-password" value={password}
                   onChange={(e) => setPassword(e.target.value)} placeholder="At least 8 characters" autoFocus />
            <button type="button" className="input-action" onClick={() => setShow((s) => !s)}>
              {show ? "Hide" : "Show"}
            </button>
          </div>
        </label>
        <label className="field">
          <span>Repeat new password</span>
          <input type={show ? "text" : "password"} autoComplete="new-password" value={confirm}
                 onChange={(e) => setConfirm(e.target.value)} />
        </label>
        <button type="submit" className="btn btn-primary btn-block" disabled={busy}>
          {busy ? "Saving…" : "Save new password"}
        </button>
      </form>
    </AuthLayout>
  );
}
