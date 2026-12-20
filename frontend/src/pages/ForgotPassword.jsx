import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import AuthLayout from "./AuthLayout.jsx";

export default function ForgotPassword() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [sent, setSent] = useState(null);

  async function submit(e) {
    e.preventDefault();
    setError(null);
    if (!email.trim()) {
      setError("Enter the email address of your account.");
      return;
    }
    setBusy(true);
    try {
      const res = await api.forgotPassword(email.trim());
      setSent(res.message);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout
      title="Forgot your password?"
      subtitle="Enter your email and we'll send you a link to choose a new one."
      footer={<>Remembered it? <Link to="/login">Back to sign in</Link></>}
    >
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {sent ? (
        <div className="alert alert-ok" role="status">
          {sent} Check your inbox, and your spam folder too.
        </div>
      ) : (
        <form className="form" onSubmit={submit} noValidate>
          <label className="field">
            <span>Email</span>
            <input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)}
                   placeholder="you@example.com" autoFocus />
          </label>
          <button type="submit" className="btn btn-primary btn-block" disabled={busy}>
            {busy ? "Sending…" : "Send reset link"}
          </button>
        </form>
      )}
    </AuthLayout>
  );
}
