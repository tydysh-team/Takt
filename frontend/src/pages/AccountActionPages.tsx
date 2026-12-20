import { useState, type SyntheticEvent } from "react";
import { Link, useLocation, type Location } from "react-router-dom";

import { ApiError, readableError } from "../api/client";
import { PublicShell } from "../components/PublicShell";
import { Button } from "../components/ui/Button";
import { Alert } from "../components/ui/Feedback";
import { Input } from "../components/ui/FormField";
import { actionToken, clearActionFragment } from "../features/auth/action-link";
import { authApi } from "../features/auth/auth-api";
import { useAuth } from "../features/auth/auth-context";
import { useResendCooldown } from "../features/auth/use-resend-cooldown";

export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [pending, setPending] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [remaining, startCooldown] = useResendCooldown();
  const submit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending || remaining > 0) return;
    setPending(true); setError(null);
    try {
      const resendAfter = await authApi.requestPasswordReset(email.trim().toLowerCase());
      setSent(true); startCooldown(resendAfter ?? 60);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 429) startCooldown(reason.retryAfter ?? 60);
      setError(readableError(reason));
    } finally { setPending(false); }
  };
  return <PublicShell><div className="auth-card"><div className="auth-card__heading">
    <p className="eyebrow">Takt</p><h2>Восстановление пароля</h2>
    <p>Восстановление пароля доступно только для аккаунтов с подтверждённой электронной почтой.</p>
  </div>
    {sent ? <Alert>Если восстановление доступно для указанного аккаунта, вы получите письмо со ссылкой. Если письмо не пришло, проверьте папку «Спам» и повторите запрос, когда кнопка станет доступна.</Alert> : null}
    {error ? <Alert tone="error">{error}</Alert> : null}
    <form className="form-stack" onSubmit={(event) => void submit(event)}>
      <Input label="Электронная почта" type="email" autoComplete="email" value={email} onChange={(event) => { setEmail(event.target.value); }} required />
      <Button type="submit" loading={pending} disabled={pending || remaining > 0}>{remaining > 0 ? `Повторить через ${String(remaining)} с` : "Отправить ссылку"}</Button>
    </form><p className="auth-card__switch"><Link to="/login">Вернуться ко входу</Link></p>
  </div></PublicShell>;
}

export function ResetPasswordPage() {
  const location = useLocation();
  return <ResetPasswordAction key={location.key + location.hash} location={location} />;
}

function ResetPasswordAction({ location }: { location: Location }) {
  const { status, endSession } = useAuth();
  const token = actionToken(location.hash);
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [visible, setVisible] = useState(false);
  const [pending, setPending] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending || !token) return;
    if (password.length < 8 || password.length > 128) { setError("Пароль должен содержать от 8 до 128 символов."); return; }
    if (password !== repeat) { setError("Пароли не совпадают."); return; }
    setPending(true); setError(null);
    try {
      await authApi.confirmPasswordReset(token, password);
      clearActionFragment(location.pathname, location.hash);
      setPassword(""); setRepeat(""); setDone(true);
      if (status === "authenticated") {
        try { await authApi.currentUser(); }
        catch (reason) {
          if (reason instanceof ApiError && reason.status === 401) endSession();
        }
      }
    } catch (reason) {
      setError(reason instanceof ApiError && reason.code === "account_action_invalid"
        ? "Ссылка недействительна или срок её действия истёк. Запросите новую." : readableError(reason));
    } finally { setPending(false); }
  };
  return <PublicShell><div className="auth-card"><div className="auth-card__heading"><p className="eyebrow">Takt</p><h2>Восстановление пароля</h2><p>Введите новый пароль для вашего аккаунта.</p></div>
    {done ? <><Alert>Пароль успешно изменён</Alert><p className="auth-card__switch"><Link to="/login">Перейти ко входу</Link></p></> : !token ? <><Alert tone="error">Ссылка отсутствует. Откройте её снова из письма или запросите новую.</Alert><Link to="/forgot-password">Запросить новую ссылку</Link></> : <>
      {error ? <><Alert tone="error">{error}</Alert><Link to="/forgot-password">Запросить новую ссылку</Link></> : null}
      <form className="form-stack" onSubmit={(event) => void submit(event)}>
        <Input id="reset-new-password" label="Новый пароль" type={visible ? "text" : "password"} autoComplete="new-password" value={password} onChange={(event) => { setPassword(event.target.value); }} required minLength={8} maxLength={128} hint="От 8 до 128 символов" />
        <Input id="reset-repeat-password" label="Повторите пароль" type={visible ? "text" : "password"} autoComplete="new-password" value={repeat} onChange={(event) => { setRepeat(event.target.value); }} required />
        <Button type="button" variant="ghost" onClick={() => { setVisible((value) => !value); }}>{visible ? "Скрыть пароль" : "Показать пароль"}</Button>
        <Button type="submit" loading={pending} disabled={pending}>Сохранить новый пароль</Button>
      </form></>}
  </div></PublicShell>;
}

export function VerifyEmailPage() {
  const location = useLocation();
  return <VerifyEmailAction key={location.key + location.hash} location={location} />;
}

function VerifyEmailAction({ location }: { location: Location }) {
  const { status, user, updateCurrentUser } = useAuth();
  const token = actionToken(location.hash);
  const login = { pathname: "/login", hash: token ? location.hash : "" };
  const requestAnother = status === "authenticated"
    ? <Link to="/profile/security">К настройкам безопасности</Link>
    : <Link to="/login">Войти для повторного запроса письма</Link>;
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [pending, setPending] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending || !token || !password) return;
    setPending(true); setError(null);
    try {
      await authApi.confirmVerification(token, password);
      clearActionFragment(location.pathname, location.hash);
      setPassword(""); setDone(true);
      void authApi.currentUser().then(updateCurrentUser).catch(() => undefined);
    } catch (reason) {
      setError(reason instanceof ApiError && reason.code === "account_action_invalid"
        ? "Ссылка недействительна или срок её действия истёк. Запросите новую в профиле." : readableError(reason));
    } finally { setPending(false); }
  };
  return <PublicShell><div className="auth-card"><div className="auth-card__heading"><p className="eyebrow">Takt</p><h2>Подтверждение электронной почты</h2><p>Для подтверждения адреса введите текущий пароль.</p></div>
    {done ? <><Alert>Электронная почта подтверждена по ссылке</Alert><Link to="/profile/security">Перейти в профиль</Link></>
      : !token ? <>{user?.email_verified_at
        ? <Alert>Электронная почта аккаунта уже подтверждена</Alert>
        : <Alert tone="error">Ссылка отсутствует или недействительна. Откройте письмо или запросите новую ссылку.</Alert>}
        {requestAnother}</>
      : status === "bootstrapping" ? <p>Проверяем вход…</p>
      : status !== "authenticated" ? <><p>Войдите в аккаунт и пройдите 2FA, если она включена.</p><Link to={login} state={{ from: "/verify-email" }}>Перейти ко входу</Link></>
      : <>{error ? <><Alert tone="error">{error}</Alert>{requestAnother}</> : null}<form className="form-stack" onSubmit={(event) => void submit(event)}>
          <Input label="Текущий пароль" type={visible ? "text" : "password"} autoComplete="current-password" value={password} onChange={(event) => { setPassword(event.target.value); }} required />
          <Button type="button" variant="ghost" onClick={() => { setVisible((value) => !value); }}>{visible ? "Скрыть пароль" : "Показать пароль"}</Button>
          <Button type="submit" loading={pending} disabled={pending || !password}>Подтвердить почту</Button>
        </form></>}
  </div></PublicShell>;
}
