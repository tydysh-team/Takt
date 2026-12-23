import { z } from "zod";

import { ApiError, apiRequest, withAuthCookieLock } from "../../api/client";
import type {
  AccessTokenResponse,
  CurrentUser,
  LoginPayload,
  RegisterPayload,
} from "../../api/types";

const currentUserSchema = z.object({
  id: z.uuid(),
  email: z.email(),
  email_verified_at: z.iso.datetime({ offset: true }).nullable().catch(null),
  role: z.enum(["TEACHER", "STUDENT", "ADMIN"]),
  first_name: z.string().min(1),
  last_name: z.string().min(1),
  middle_name: z.string().nullable(),
});

function resendAfter(response: Response): number | null {
  const value = response.headers.get("X-Resend-After");
  if (value === null) return null;
  const seconds = Number(value);
  return Number.isFinite(seconds) && seconds >= 0 ? Math.ceil(seconds) : null;
}

export const authApi = {
  currentUser: async (): Promise<CurrentUser> => {
    const payload = await apiRequest<unknown>("/me", { retryAfterRefresh: false });
    const result = currentUserSchema.safeParse(payload);
    if (!result.success) {
      throw new ApiError(
        "invalid_response",
        "Некорректный ответ сервера. Попробуйте войти снова.",
        200,
      );
    }
    return result.data;
  },
  login: (payload: LoginPayload) =>
    apiRequest<AccessTokenResponse | { mfa_required: true; challenge: string; expires_in: number }>("/auth/login", {
      method: "POST",
      body: payload,
      authenticated: false,
      retryAfterRefresh: false,
    }),
  verifyMfaLogin: (payload: { challenge: string; code: string }) =>
    apiRequest<AccessTokenResponse>("/auth/mfa/verify", {
      method: "POST",
      body: payload,
      authenticated: false,
      retryAfterRefresh: false,
    }),
  register: (payload: RegisterPayload) =>
    apiRequest<undefined>("/auth/register", {
      method: "POST",
      body: payload,
      authenticated: false,
      retryAfterRefresh: false,
    }),
  logout: () =>
    withAuthCookieLock((signal) => apiRequest<undefined>("/auth/logout", {
      ...(signal && { signal }),
      method: "POST",
      authenticated: false,
      retryAfterRefresh: false,
      csrf: true,
    })),
  changePassword: (payload: { current_password: string; new_password: string }) =>
    apiRequest<undefined>("/auth/change-password", {
      method: "POST",
      body: payload,
      csrf: true,
    }),
  requestVerification: async () => {
    const response = await apiRequest<Response>("/auth/email-verification/request", { method: "POST", csrf: true, responseType: "raw" });
    return resendAfter(response);
  },
  confirmVerification: (token: string, current_password: string) =>
    apiRequest<undefined>("/auth/email-verification/confirm", { method: "POST", body: { token, current_password }, csrf: true, retryAfterRefresh: false }),
  requestPasswordReset: async (email: string) => {
    const response = await apiRequest<Response>("/auth/password-reset/request", { method: "POST", body: { email }, authenticated: false, retryAfterRefresh: false, responseType: "raw" });
    return resendAfter(response);
  },
  confirmPasswordReset: (token: string, new_password: string) =>
    apiRequest<undefined>("/auth/password-reset/confirm", { method: "POST", body: { token, new_password }, authenticated: false, retryAfterRefresh: false }),
};
