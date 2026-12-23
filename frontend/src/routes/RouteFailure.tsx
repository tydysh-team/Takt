import { ErrorState } from "../components/ui/Feedback";

export function RouteFailure() {
  return (
    <main>
      <ErrorState
        message="Страница временно недоступна. Обновите её, чтобы повторить загрузку."
        onRetry={() => { window.location.reload(); }}
      />
    </main>
  );
}
