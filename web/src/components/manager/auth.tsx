import { useState, type FormEvent } from "react";
import { t } from "@/lib/i18n";
import { ArrowRight, KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Field, Logo } from "./common";
import { useManager } from "./store";
import { ApiError, apiFetch } from "@/lib/api";

const FIRST_ADMIN_COMMAND = "ddev hub-adduser you@example.com --admin";

function loginErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "web.invalid_credentials") return t("Invalid email or password.");
    if (error.code === "web.rate_limited") return t("Too many attempts. Try again later.");
    if (error.code === "web.network_error") return t("Unable to reach the server.");
  }
  return t("Sign in failed. Please try again.");
}

function passwordErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "web.invalid_credentials") return t("Current password is incorrect.");
    if (error.code === "web.network_error") return t("Unable to reach the server.");
    if (error.code === "web.validation_error" && error.params["field"] === "current_password") {
      return t("Current password is incorrect.");
    }
  }
  return t("Password change failed.");
}

export function Login() {
  const { login, hasAdmin } = useManager();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await login(email, password);
    } catch (loginError) {
      setError(loginErrorMessage(loginError));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="auth-page">
      <Logo />
      <div className="auth-card">
        <h1>{t("Welcome back")}</h1>
        <p>{t("Sign in to your development environment.")}</p>
        <form onSubmit={submit}>
          <Field label={t("Email address")}>
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder={t("you@company.com")}
              autoComplete="email"
            />
          </Field>
          <Field label={t("Password")}>
            <input
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={t("Enter your password")}
              autoComplete="current-password"
            />
          </Field>
          {error && (
            <p role="alert" className="text-destructive text-sm">
              {error}
            </p>
          )}
          <Button type="submit" className="w-full" disabled={loading} aria-busy={loading}>
            {loading ? (
              t("Signing in…")
            ) : (
              <>
                {t("Sign in")}
                <ArrowRight />
              </>
            )}
          </Button>
        </form>
        {hasAdmin === false && (
          <div className="banner mt-6" role="note">
            <span>
              {t("No administrator exists yet. Create one with")}{" "}
              <code className="mono text-primary text-xs">{FIRST_ADMIN_COMMAND}</code>
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

export function PasswordChange() {
  const { refreshMe } = useManager();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (newPassword.length < 12) {
      setError(t("Password must be at least 12 characters."));
      return;
    }
    if (newPassword !== confirmation) {
      setError(t("Passwords do not match."));
      return;
    }
    setLoading(true);
    try {
      await apiFetch<void>("/api/profile/password", {
        method: "POST",
        json: { current_password: currentPassword, new_password: newPassword },
      });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmation("");
      await refreshMe();
    } catch (changeError) {
      setError(passwordErrorMessage(changeError));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="auth-page">
      <Logo />
      <div className="auth-card">
        <h1>{t("Change your password")}</h1>
        <p>{t("You must choose a new password before continuing.")}</p>
        <form onSubmit={submit}>
          <Field label={t("Current password")}>
            <input
              type="password"
              required
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              placeholder={t("Enter your password")}
              autoComplete="current-password"
            />
          </Field>
          <Field label={t("New password")}>
            <input
              type="password"
              required
              minLength={12}
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder={t("At least 12 characters")}
              autoComplete="new-password"
            />
          </Field>
          <Field label={t("Confirm password")}>
            <input
              type="password"
              required
              minLength={12}
              value={confirmation}
              onChange={(e) => setConfirmation(e.target.value)}
              placeholder={t("At least 12 characters")}
              autoComplete="new-password"
            />
          </Field>
          {error && (
            <p role="alert" className="text-destructive text-sm">
              {error}
            </p>
          )}
          <Button type="submit" className="w-full" disabled={loading} aria-busy={loading}>
            {loading ? (
              t("Updating password…")
            ) : (
              <>
                <KeyRound />
                {t("Update password")}
              </>
            )}
          </Button>
        </form>
      </div>
    </div>
  );
}
