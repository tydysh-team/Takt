// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

vi.mock("../shared/config/environment", () => ({
  environment: { apiBaseUrl: "http://api.example" },
}));

import { ApiError, getAccessToken, setAccessToken } from "../api/client";
import type { CurrentUser } from "../api/types";
import { AuthContext } from "../features/auth/auth-context";
import { SessionGate } from "../routes/guards";
import { LoginPage } from "./LoginPage";

const user: CurrentUser = {
  id: "8f87f4b3-30ce-4fce-baf0-402ca849edc9",
  email: "teacher@example.com",
  role: "TEACHER",
  first_name: "Ada",
  last_name: "Lovelace",
  middle_name: null,
};

function LocationProbe() {
  const location = useLocation();
  return <span data-testid="path">{location.pathname}{location.hash}</span>;
}

type VerifyMfaLogin = (payload: { challenge: string; code: string }) => Promise<CurrentUser>;

function LoginHarness({ verify, verificationHash }: {
  verify: VerifyMfaLogin;
  verificationHash?: string | undefined;
}) {
  const [account, setAccount] = useState<CurrentUser | null>(null);
  const initialEntry = verificationHash
    ? { pathname: "/login", hash: verificationHash, state: { from: "/verify-email" } }
    : "/login";
  return (
    <AuthContext.Provider value={{
      status: account ? "authenticated" : "unauthenticated",
      user: account,
      login: () => Promise.resolve({ mfa_required: true as const, challenge: "memory-only-challenge" }),
      verifyMfaLogin: async (payload) => {
        const authenticated = await verify(payload);
        setAccount(authenticated);
        return authenticated;
      },
      register: vi.fn(), logout: vi.fn(), endSession: vi.fn(), updateCurrentUser: vi.fn(),
    }}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <Routes>
          <Route element={<SessionGate publicOnly />}>
            <Route path="/login" element={<LoginPage />} />
          </Route>
          <Route path="/dashboard" element={<main />} />
          <Route path="/verify-email" element={<main />} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </AuthContext.Provider>
  );
}

function renderLogin(verify: VerifyMfaLogin, verificationHash?: string) {
  render(<LoginHarness verify={verify} verificationHash={verificationHash} />);
}

async function enterPasswordStep() {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "teacher@example.com" } });
  fireEvent.change(screen.getByLabelText("Пароль"), { target: { value: "StrongPass!123" } });
  fireEvent.click(screen.getByRole("button", { name: "Войти" }));
  await screen.findByLabelText("Код из приложения");
}

afterEach(() => {
  cleanup();
  setAccessToken(null);
});

describe("login with MFA", () => {
  const verificationHash = "#token=" + "a".repeat(43);

  it.each([
    { target: "/dashboard", hash: undefined },
    { target: "/verify-email" + verificationHash, hash: verificationHash },
  ])("completes MFA before redirecting to $target", async ({ target, hash }) => {
    const verify = vi.fn(() => Promise.resolve(user));
    renderLogin(verify, hash);
    await enterPasswordStep();
    expect(screen.getByTestId("path").textContent).toBe("/login" + (hash ?? ""));
    expect(getAccessToken()).toBeNull();
    fireEvent.change(screen.getByLabelText("Код из приложения"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить вход" }));
    await waitFor(() => { expect(verify).toHaveBeenCalledWith({ challenge: "memory-only-challenge", code: "123456" }); });
    await waitFor(() => { expect(screen.getByTestId("path").textContent).toBe(target); });
  });

  it("returns to password entry after an expired challenge", async () => {
    const verify = vi.fn((): Promise<CurrentUser> =>
      Promise.reject(new ApiError("mfa_challenge_invalid", "Истёк срок подтверждения", 401)));
    renderLogin(verify);
    await enterPasswordStep();
    fireEvent.click(screen.getByRole("button", { name: "Использовать резервный код" }));
    fireEvent.change(screen.getByLabelText("Резервный код"), { target: { value: "ABCDEF123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить вход" }));
    await screen.findByLabelText("Пароль");
    expect(screen.getByTestId("path").textContent).toBe("/login");
    expect(getAccessToken()).toBeNull();
  });
});
