import { createBrowserRouter, Navigate } from "react-router-dom";

import { AppShell } from "../components/AppShell";
import { DashboardPage } from "../pages/DashboardPage";
import { HomePage } from "../pages/HomePage";
import { LoginPage } from "../pages/LoginPage";
import { ForgotPasswordPage, ResetPasswordPage, VerifyEmailPage } from "../pages/AccountActionPages";
import { NotFoundPage } from "../pages/NotFoundPage";
import { ProfilePage } from "../pages/ProfilePage";
import { RegisterPage } from "../pages/RegisterPage";
import { StudentsPage } from "../pages/StudentsPage";
import { TeachersPage } from "../pages/TeachersPage";
import { LoadingState } from "../components/ui/Feedback";
import { RoleGate, SessionGate } from "./guards";
import { LegacyTeacherProfileRedirect } from "./LegacyTeacherProfileRedirect";
import { RouteFailure } from "./RouteFailure";

export const router = createBrowserRouter([
  {
    path: "/",
    element: <HomePage />,
  },
  { path: "/forgot-password", element: <ForgotPasswordPage /> },
  { path: "/reset-password", element: <ResetPasswordPage /> },
  { path: "/verify-email", element: <VerifyEmailPage /> },
  {
    element: <SessionGate publicOnly />,
    children: [
      { path: "/login", element: <LoginPage /> },
      { path: "/register", element: <RegisterPage /> },
    ],
  },
  {
    element: <SessionGate />,
    errorElement: <RouteFailure />,
    hydrateFallbackElement: <LoadingState label="Загружаем страницу…" />,
    children: [
      { element: <AppShell />,
        children: [
          { path: "/profile", element: <ProfilePage /> },
          { path: "/profile/security", element: <ProfilePage /> },
          { path: "/profile/security/password", element: <ProfilePage /> },
          { path: "/profile/security/2fa", element: <ProfilePage /> },
          {
            element: <RoleGate allowed={["TEACHER", "STUDENT"]} />,
            children: [
              { path: "/dashboard", element: <DashboardPage /> },
              {
                path: "/schedule",
                lazy: () => import("../pages/SchedulePage").then(({ SchedulePage }) => ({ Component: SchedulePage })),
              },
              { path: "/teacher-profile", element: <Navigate to="/profile" replace /> },
              {
                path: "/homework",
                lazy: () => import("../pages/HomeworkPage").then(({ HomeworkPage }) => ({ Component: HomeworkPage })),
              },
              {
                element: <RoleGate allowed={["TEACHER"]} />,
                children: [
                  { path: "/students", element: <StudentsPage /> },
                  {
                    path: "/students/:id",
                    lazy: () => import("../pages/StudentDetailPage").then(({ StudentDetailPage }) => ({ Component: StudentDetailPage })),
                  },
                ],
              },
              {
                element: <RoleGate allowed={["STUDENT"]} />,
                children: [
                  { path: "/teachers", element: <TeachersPage /> },
                  {
                    path: "/teachers/:id",
                    lazy: () => import("../pages/TeacherDetailPage").then(({ TeacherDetailPage }) => ({ Component: TeacherDetailPage })),
                  },
                  { path: "/teacher-profile/:id", element: <LegacyTeacherProfileRedirect /> },
                  {
                    path: "/progress",
                    lazy: () => import("../features/progress/StudentProgressPage").then(({ StudentProgressPage }) => ({ Component: StudentProgressPage })),
                  },
                ],
              },
              { path: "*", element: <NotFoundPage /> },
            ],
          },
        ],
      },
    ],
  },
]);

