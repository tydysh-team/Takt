// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { CurrentUser } from "../../api/types";
import { AuthContext } from "./auth-context";
import { SecurityHub } from "./SecurityHub";

vi.mock("../../shared/config/environment", () => ({
  environment: { apiBaseUrl: "http://api.example" },
}));
vi.mock("./mfa-status", () => ({
  useMfaStatus: () => ({ data: { enabled: false }, isLoading: false, isError: false }),
}));

const user: CurrentUser = {
  id: "8f87f4b3-30ce-4fce-baf0-402ca849edc9",
  email: "teacher@example.com",
  role: "TEACHER",
  first_name: "Ada",
  last_name: "Lovelace",
  middle_name: null,
};
const verifiedAt = "2026-12-14T08:30:00Z";

function ProfileSecurity({ initialVerification }: { initialVerification: string | null }) {
  const [currentUser, setCurrentUser] = useState<CurrentUser>({ ...user, email_verified_at: initialVerification });
  return <AuthContext.Provider value={{
    status: "authenticated", user: currentUser, updateCurrentUser: setCurrentUser,
    login: vi.fn(), verifyMfaLogin: vi.fn(), register: vi.fn(), logout: vi.fn(), endSession: vi.fn(),
  }}>
    <MemoryRouter><SecurityHub /></MemoryRouter>
  </AuthContext.Provider>;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it.each([
  [null, { email_verified_at: verifiedAt }, "Подтверждена", false],
  [verifiedAt, {}, "Не подтверждена", true],
  [verifiedAt, { email_verified_at: "invalid" }, "Не подтверждена", true],
] as const)("shows the verification status from the current API response (%j)", async (initial, fields, label, canVerify) => {
  vi.stubGlobal("fetch", vi.fn<typeof fetch>().mockResolvedValue(
    Response.json({ ...user, ...fields }),
  ));
  render(<ProfileSecurity initialVerification={initial} />);

  expect(await screen.findByText(label)).toBeTruthy();
  expect(Boolean(screen.queryByRole("button", { name: "Подтвердить почту" }))).toBe(canVerify);
});
