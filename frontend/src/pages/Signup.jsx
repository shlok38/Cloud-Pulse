import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import GoogleButton from "../components/GoogleButton.jsx";
import AuthLayout from "./AuthLayout.jsx";

// Mirrors the backend rules in backend/app/models.py (the server is the real check).
function passwordProblems(pw) {
  const problems = [];
  if (pw.length < 8) problems.push("at least 8 characters");
  if (!/[A-Za-z]/.test(pw)) problems.push("a letter");
  if (!/\d/.test(pw)) problems.push("a number");
  return problems;
}

export default function Signup() {
  const { signup } = useAuth();
  const navigate = useNavigate();
  const [form, setForm] = useState({ fullName: "", email: "", password: "", confirm: "" });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const problems = passwordProblems(form.password);

  async function submit(e) {
    e.preventDefault();
    setError(null);
    if (!form.fullName.trim()) return setError("Enter your full name.");
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(form.email.trim())) return setError("Enter a valid email address.");
    if (problems.length) return setError(`Password needs ${problems.join(", ")}.`);
    if (form.password !== form.confirm) return setError("Passwords do not match.");
    setBusy(true);
    try {
      await signup(form.fullName.trim(), form.email.trim(), form.password);
      navigate("/app", { replace: true });
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <AuthLayout
      title="Create your account"
      subtitle="New accounts can view dashboards and alerts."
      footer={<>Already have an account? <Link to="/login">Sign in</Link></>}
    >
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      <GoogleButton label="Sign up with Google" />
      <form className="form" onSubmit={submit} noValidate>
        <label className="field">
          <span>Full name</span>
          <input autoComplete="name" value={form.fullName} onChange={set("fullName")} placeholder="Ada Lovelace"
                 maxLength={100} autoFocus />
        </label>
        <label className="field">
          <span>Email</span>
          <input type="email" autoComplete="email" value={form.email} onChange={set("email")}
                 placeholder="you@example.com" />
        </label>
        <label className="field">
          <span>Password</span>
          <input type="password" autoComplete="new-password" value={form.password} onChange={set("password")}
                 placeholder="At least 8 characters" />
          <small className={form.password && problems.length ? "hint hint-bad" : "hint"}>
            {form.password && !problems.length ? "✓ Strong enough" : "Use 8+ characters with a letter and a number."}
          </small>
        </label>
        <label className="field">
          <span>Confirm password</span>
          <input type="password" autoComplete="new-password" value={form.confirm} onChange={set("confirm")}
                 placeholder="Repeat your password" />
        </label>
        <button type="submit" className="btn btn-primary btn-block" disabled={busy}>
          {busy ? "Creating account…" : "Create account"}
        </button>
      </form>
      <p className="muted small center"><Link to="/">← Back to home</Link></p>
    </AuthLayout>
  );
}
