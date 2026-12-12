import { Link } from "react-router-dom";
import { useEffect, useState } from "react";

import { ApiError, readableError } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { useAuth } from "./auth-context";
import { authApi } from "./auth-api";
import { Alert } from "../../components/ui/Feedback";
import { useMfaStatus } from "./mfa-status";

export function SecurityHub() {
  const status = useMfaStatus();
  const { user, updateCurrentUser } = useAuth();
  const [pending, setPending] = useState(false);
  const [remaining, setRemaining] = useState(0);
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => {
    if (remaining <= 0) return;
    const timer = window.setTimeout(() => { setRemaining((value) => value - 1); }, 1000);
    return () => { window.clearTimeout(timer); };
  }, [remaining]);
  useEffect(() => {
    void authApi.currentUser().then(updateCurrentUser).catch(() => undefined);
  }, [updateCurrentUser]);
  const requestEmail = async () => {
    if (pending || remaining > 0) return;
    setPending(true); setMessage(null);
    try {
      await authApi.requestVerification();
      setMessage("Письмо отправлено. Проверьте почту и откройте ссылку из письма.");
      setRemaining(60);
    } catch (error) {
      setMessage(readableError(error));
      if (error instanceof ApiError && error.status === 429) setRemaining(error.retryAfter ?? 60);
    } finally { setPending(false); }
  };

  return <div className="security-hub">
    <div className="security-hub__item" style={{ cursor: "default" }}>
      <span className="security-hub__icon" aria-hidden="true">✉</span>
      <span className="security-hub__copy"><strong>Электронная почта</strong><small>{user?.email}</small>
        <span className="security-hub__status">{user?.email_verified_at ? "Подтверждена" : "Не подтверждена"}</span>
        <small>Подтвердите электронную почту, чтобы иметь возможность восстановить пароль. Без подтверждённой почты восстановление доступа будет недоступно.</small>
        {message ? <small role="status">{message}</small> : null}
      </span>
      {!user?.email_verified_at ? <Button type="button" disabled={pending || remaining > 0} loading={pending} onClick={() => void requestEmail()}>
        {remaining > 0 ? `Повторить через ${String(remaining)} с` : "Подтвердить почту"}</Button> : null}
    </div>
    <Link className="security-hub__item" to="/profile/security/password">
      <span className="security-hub__icon" aria-hidden="true">🔒</span>
      <span className="security-hub__copy"><strong>Смена пароля</strong><small>Обновите пароль для входа в аккаунт</small></span>
      <span className="security-hub__arrow" aria-hidden="true">→</span>
    </Link>
    <Link className="security-hub__item" to="/profile/security/2fa">
      <span className="security-hub__icon" aria-hidden="true">🛡</span>
      <span className="security-hub__copy"><strong>Двухфакторная аутентификация</strong><small>Защитите вход кодом из приложения</small>
        <span className="security-hub__status">{status.isLoading ? "Загружаем статус…" : status.isError ? "Статус недоступен" : status.data?.enabled ? "Включена" : "Не подключена"}</span>
      </span>
      <span className="security-hub__arrow" aria-hidden="true">→</span>
    </Link>
    {status.isError ? <Alert tone="error">Не удалось загрузить статус 2FA.</Alert> : null}
  </div>;
}
