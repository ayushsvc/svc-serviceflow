"use client";

import { FormEvent, useState } from "react";

export default function InvitationAccept({
  invitationToken,
  onComplete,
}: {
  invitationToken: string;
  onComplete: (email: string) => void;
}) {
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function accept(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    setSubmitting(true);
    try {
      const response = await fetch("/api/v1/auth/invitations/accept", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: invitationToken, password }),
      });
      if (!response.ok) {
        const detail = (await response.json().catch(() => null))?.detail;
        if (response.status === 400) {
          setError("This invitation is invalid, expired, or cancelled.");
        } else if (typeof detail === "string") {
          setError(detail);
        } else if (Array.isArray(detail) && typeof detail[0]?.msg === "string") {
          setError(detail[0].msg);
        } else {
          setError("Unable to activate this account. Please try again.");
        }
        return;
      }
      const result = (await response.json()) as { email: string };
      onComplete(result.email);
    } catch {
      setError("Unable to reach the service. Check your connection and try again.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="login-page">
      <section className="login-panel">
        <div className="login-brand"><img src="/svc-logo.png" alt="SVC Infosystems" /><span>SVC ServiceFlow</span></div>
        <div className="login-copy"><p className="kicker">ACCOUNT INVITATION</p><h1>Welcome to ServiceFlow</h1><p>Set a password to activate your invited account.</p></div>
        <div className="login-footer"><span>Request to Resolution</span><span>v1.0</span></div>
      </section>
      <section className="login-form-wrap">
        <form className="login-form" onSubmit={(event) => void accept(event)}>
          <div className="mobile-brand"><img src="/svc-logo.png" alt="SVC Infosystems" /><strong>SVC ServiceFlow</strong></div>
          <p className="kicker">SET UP YOUR ACCOUNT</p>
          <h2>Choose a password</h2>
          <p className="form-help">Use at least 10 characters. This invitation can only be used once.</p>
          <label>
            Password
            <div className="password-input-wrap">
              <input type={showPassword ? "text" : "password"} value={password} onChange={(event) => setPassword(event.target.value)} minLength={10} maxLength={72} autoComplete="new-password" required />
              <button type="button" className="password-toggle-btn" aria-label={showPassword ? "Hide password" : "Show password"} aria-pressed={showPassword} onMouseDown={(event) => event.preventDefault()} onClick={() => setShowPassword((current) => !current)}>
                {showPassword ? "Hide" : "Show"}
              </button>
            </div>
          </label>
          <label>
            Confirm password
            <div className="password-input-wrap">
              <input type={showConfirmPassword ? "text" : "password"} value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} minLength={10} maxLength={72} autoComplete="new-password" required />
              <button type="button" className="password-toggle-btn" aria-label={showConfirmPassword ? "Hide confirm password" : "Show confirm password"} aria-pressed={showConfirmPassword} onMouseDown={(event) => event.preventDefault()} onClick={() => setShowConfirmPassword((current) => !current)}>
                {showConfirmPassword ? "Hide" : "Show"}
              </button>
            </div>
          </label>
          {error && <p className="error" role="alert">{error}</p>}
          <button className="primary-button login-button" type="submit" disabled={submitting}>{submitting ? "Activating…" : "Activate account"}</button>
        </form>
      </section>
    </main>
  );
}
