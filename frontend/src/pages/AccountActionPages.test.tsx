// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { CurrentUser } from "../api/types";
import { ApiError } from "../api/client";
import { AuthContext, type SessionStatus } from "../features/auth/auth-context";
import { ResetPasswordPage, VerifyEmailPage } from "./AccountActionPages";

const mocks = vi.hoisted(() => ({
  confirmVerification: vi.fn(),
  confirmPasswordReset: vi.fn(),
  currentUser: vi.fn(),
}));
vi.mock("../shared/config/environment", () => ({
  environment: { apiBaseUrl: "http://api.example" },
}));
vi.mock("../features/auth/auth-api", () => ({ authApi: mocks }));

const first = "a".repeat(43);
const second = "b".repeat(43);
const user: CurrentUser = {
  id: "qa", role: "TEACHER", email: "qa@example.com",
  first_name: "Synthetic", last_name: "Account", middle_name: null,
};

function setup(url: string, account: CurrentUser | null = user, status: SessionStatus = "authenticated") {
  const router = createMemoryRouter([
    { path: "/verify-email", element: <VerifyEmailPage /> },
    { path: "/reset-password", element: <ResetPasswordPage /> },
  ], { initialEntries: [url] });
  render(<AuthContext.Provider value={{
    user: account, status, updateCurrentUser: vi.fn(),
    login: vi.fn(), verifyMfaLogin: vi.fn(), register: vi.fn(), logout: vi.fn(), endSession: vi.fn(),
  }}><RouterProvider router={router} /></AuthContext.Provider>);
  return router;
}

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it("uses the current verification link after the route has already mounted", async () => {
  const router = setup(`/verify-email#token=${first}`);
  fireEvent.change(screen.getByLabelText("Текущий пароль"), { target: { value: "old-draft" } });
  await act(() => router.navigate(`/verify-email#token=${second}`));
  const input = screen.getByLabelText<HTMLInputElement>("Текущий пароль");
  expect(input.value).toBe("");
  mocks.confirmVerification.mockResolvedValue(undefined);
  mocks.currentUser.mockResolvedValue(user);
  fireEvent.change(input, { target: { value: "synthetic-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
  expect(await screen.findByText("Электронная почта подтверждена по ссылке")).toBeTruthy();
  expect(mocks.confirmVerification).toHaveBeenCalledExactlyOnceWith(second, "synthetic-password");
});

it("differentiates existing verification and rejects the action error without displaying success", async () => {
  const router = setup("/verify-email", { ...user, email_verified_at: "2026-12-14T08:30:00Z" });
  expect(screen.getByText("Электронная почта аккаунта уже подтверждена")).toBeTruthy();
  expect(screen.queryByText("Электронная почта подтверждена по ссылке")).toBeNull();
  await act(() => router.navigate(`/verify-email#token=${first}`));
  mocks.confirmVerification.mockRejectedValue(new ApiError("account_action_invalid", "Invalid", 400));
  fireEvent.change(screen.getByLabelText("Текущий пароль"), { target: { value: "synthetic-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Подтвердить почту" }));
  expect(await screen.findByText(/Ссылка недействительна или срок её действия истёк/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "К настройкам безопасности" })).toBeTruthy();
  expect(screen.queryByText("Электронная почта подтверждена по ссылке")).toBeNull();
});

it("passes the fragment to guest sign-in and offers a retry without a link", async () => {
  const router = setup(`/verify-email#token=${first}`, null, "unauthenticated");
  expect(screen.getByRole("link", { name: "Перейти ко входу" }).getAttribute("href"))
    .toBe(`/login#token=${first}`);
  await act(() => router.navigate("/verify-email#token=invalid"));
  expect(screen.getByRole("link", { name: "Войти для повторного запроса письма" })).toBeTruthy();
});

it("offers a new reset link after expiry and reads a new fragment on the same route", async () => {
  const router = setup(`/reset-password#token=${first}`, null, "unauthenticated");
  mocks.confirmPasswordReset
    .mockRejectedValueOnce(new ApiError("account_action_invalid", "Invalid", 400))
    .mockResolvedValueOnce(undefined);
  const submit = () => {
    fireEvent.change(screen.getByLabelText("Новый пароль"), { target: { value: "synthetic-new" } });
    fireEvent.change(screen.getByLabelText("Повторите пароль"), { target: { value: "synthetic-new" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить новый пароль" }));
  };
  submit();
  expect(await screen.findByRole("link", { name: "Запросить новую ссылку" })).toBeTruthy();
  await act(() => router.navigate(`/reset-password#token=${second}`));
  submit();
  expect(await screen.findByText("Пароль успешно изменён")).toBeTruthy();
  expect(mocks.confirmPasswordReset).toHaveBeenNthCalledWith(1, first, "synthetic-new");
  expect(mocks.confirmPasswordReset).toHaveBeenNthCalledWith(2, second, "synthetic-new");
});
