import { environment } from "../shared/config/environment";
import { apiSettings } from "../shared/config/api-settings";
import { resolveApiUrl } from "../shared/config/api-url";

import { withIndexedDbAuthCookieLock } from "./auth-cookie-lock";
import type { AccessTokenResponse, ApiErrorEnvelope } from "./types";

export interface ApiErrorDetail {
  location: (string | number)[];
  code: string;
  message: string;
}

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: ApiErrorDetail[];
  readonly context: Record<string, unknown> | null;
  readonly retryAfter: number | null;

  constructor(code: string, message: string, status: number, details: ApiErrorDetail[] = [], context: Record<string, unknown> | null = null, retryAfter: number | null = null) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.details = details;
    this.context = context;
    this.retryAfter = retryAfter;
  }
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  headers?: HeadersInit;
  signal?: AbortSignal;
  body?: unknown;
  authenticated?: boolean;
  retryAfterRefresh?: boolean;
  csrf?: boolean;
  responseType?: "blob" | "raw";
}

let accessToken: string | null = null;
let tokenGeneration = 0;
let refreshRequest: Promise<string> | null = null;
let sessionExpiredHandler: (() => void) | null = null;

export function buildApiUrl(path: string): URL {
  return resolveApiUrl(environment.apiBaseUrl, path, apiSettings.prefix);
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
  tokenGeneration += 1;
}

export function getAccessToken(): string | null {
  return accessToken;
}

export function onSessionExpired(handler: (() => void) | null): void {
  sessionExpiredHandler = handler;
}

function csrfToken(): string | null {
  const cookiePrefix = `${apiSettings.csrfCookieName}=`;
  const cookie = document.cookie
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith(cookiePrefix));

  return cookie ? decodeURIComponent(cookie.slice(cookiePrefix.length)) : null;
}

function isErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  if (typeof value !== "object" || value === null || !("error" in value)) return false;
  const error = value.error;
  return (
    typeof error === "object" &&
    error !== null &&
    "code" in error &&
    typeof error.code === "string" &&
    "message" in error &&
    typeof error.message === "string"
  );
}

async function responseError(response: Response): Promise<ApiError> {
  const retrySeconds = Number(response.headers.get("Retry-After"));
  const retryAfter = Number.isFinite(retrySeconds) && retrySeconds > 0 ? Math.ceil(retrySeconds) : null;
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (isErrorEnvelope(payload)) {
    return new ApiError(
      payload.error.code,
      payload.error.message,
      response.status,
      payload.error.details ?? [],
      payload.error.context ?? null,
      retryAfter,
    );
  }

  return new ApiError(
    response.status === 401 ? "authentication_required" : "request_failed",
    "Не удалось выполнить запрос. Попробуйте ещё раз.",
    response.status,
    [],
    null,
    retryAfter,
  );
}

async function execute<T>(path: string, options: RequestOptions): Promise<T> {
  const { body, authenticated = true, csrf = false } = options;
  const headers = new Headers(options.headers);
  if (body !== undefined && !(body instanceof FormData)) headers.set("Content-Type", "application/json");
  if (authenticated && accessToken) {
    headers.set("Authorization", `Bearer ${accessToken}`);
  }
  if (csrf) {
    const token = csrfToken();
    if (token) headers.set(apiSettings.csrfHeaderName, token);
  }

  const requestInit: RequestInit = {
    headers,
    credentials: "include",
    body: body === undefined ? null : body instanceof FormData ? body : JSON.stringify(body),
  };
  if (options.method) requestInit.method = options.method;
  if (options.signal) requestInit.signal = options.signal;
  let response: Response;
  try {
    response = await fetch(buildApiUrl(path), requestInit);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(
      "network_error",
      "Не удалось связаться с сервером. Проверьте подключение и повторите попытку.",
      0,
    );
  }

  if (!response.ok) throw await responseError(response);
  if (options.responseType === "raw") return response as T;
  if (response.status === 204) return undefined as T;
  if (options.responseType === "blob") return (await response.blob()) as T;
  return (await response.json()) as T;
}

export function withAuthCookieLock<T>(task: (signal?: AbortSignal) => Promise<T>): Promise<T> {
  const name = "takt:auth-cookies:" + environment.apiBaseUrl;
  const locks = typeof navigator === "undefined" ? undefined : (navigator as Partial<Navigator>).locks;
  return locks ? locks.request(name, () => task()) : withIndexedDbAuthCookieLock(name, task);
}

export async function refreshAccessToken(): Promise<string> {
  if (refreshRequest) return refreshRequest;

  const generationAtStart = tokenGeneration;

  refreshRequest = withAuthCookieLock((signal) => execute<AccessTokenResponse>("/auth/refresh", {
    ...(signal && { signal }),
    method: "POST",
    authenticated: false,
    retryAfterRefresh: false,
    csrf: true,
  }))
    .then((response) => {
      if (generationAtStart === tokenGeneration) setAccessToken(response.access_token);
      return response.access_token;
    })
    .catch((error: unknown) => {
      if (generationAtStart === tokenGeneration) setAccessToken(null);
      throw error;
    })
    .finally(() => {
      refreshRequest = null;
    });

  return refreshRequest;
}

export async function apiRequest<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  try {
    return await execute<T>(path, options);
  } catch (error) {
    const canRefresh =
      error instanceof ApiError &&
      error.status === 401 &&
      options.authenticated !== false &&
      options.retryAfterRefresh !== false;

    if (!canRefresh) throw error;

    try {
      await refreshAccessToken();
    } catch (refreshError) {
      sessionExpiredHandler?.();
      throw refreshError;
    }

    return execute<T>(path, { ...options, retryAfterRefresh: false });
  }
}

export function readableError(error: unknown): string {
  if (!(error instanceof ApiError)) return "Произошла непредвиденная ошибка.";

  const messages: Record<string, string> = {
    invalid_credentials: "Неверный email или пароль.",
    current_password_invalid: "Неверный текущий пароль.",
    password_unchanged: "Новый пароль должен отличаться от текущего.",
    rate_limit_exceeded: "Слишком много попыток. Повторите позже.",
    invitation_invalid: "Код недействителен, истёк или уже использован.",
    invitation_not_active: "Приглашение больше не активно.",
    already_connected: "Вы уже подключены к этому преподавателю.",
    connection_not_found: "Активная связь не найдена.",
    csrf_failed: "Сессия устарела. Войдите снова.",
    forbidden: "У вас нет доступа к этой операции.",
    validation_error: "Проверьте заполнение полей.",
    lesson_start_in_past: "Нельзя создать занятие в прошлом.",
    student_not_available: "Выбранный ученик недоступен.",
    network_error: "Не удалось связаться с сервером. Проверьте подключение и повторите попытку.",
  };

  return messages[error.code] ?? error.message;
}

