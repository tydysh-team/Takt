import { createBrowserRouter, Navigate } from "react-router-dom";

import { AppShell } from "../components/AppShell";
import { DashboardPage } from "../pages/DashboardPage";
import { HomePage } from "../pages/HomePage";
import { HomeworkPage } from "../pages/HomeworkPage";
import { LoginPage } from "../pages/LoginPage";
import { ForgotPasswordPage, ResetPasswordPage, VerifyEmailPage } from "../pages/AccountActionPages";
import { NotFoundPage } from "../pages/NotFoundPage";
import { SchedulePage } from "../pages/SchedulePage";
import { ProfilePage } from "../pages/ProfilePage";
import { RegisterPage } from "../pages/RegisterPage";
import { StudentDetailPage } from "../pages/StudentDetailPage";
import { StudentsPage } from "../pages/StudentsPage";
import { TeacherDetailPage } from "../pages/TeacherDetailPage";
import { TeachersPage } from "../pages/TeachersPage";
import { StudentProgressPage } from "../features/progress/StudentProgressPage";
import { RoleGate, SessionGate } from "./guards";
import { LegacyTeacherProfileRedirect } from "./LegacyTeacherProfileRedirect";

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
              { path: "/schedule", element: <SchedulePage /> },
              { path: "/teacher-profile", element: <Navigate to="/profile" replace /> },
              { path: "/homework", element: <HomeworkPage /> },
              {
                element: <RoleGate allowed={["TEACHER"]} />,
                children: [
                  { path: "/students", element: <StudentsPage /> },
                  { path: "/students/:id", element: <StudentDetailPage /> },
                ],
              },
              {
                element: <RoleGate allowed={["STUDENT"]} />,
                children: [
                  { path: "/teachers", element: <TeachersPage /> },
                  { path: "/teachers/:id", element: <TeacherDetailPage /> },
                  { path: "/teacher-profile/:id", element: <LegacyTeacherProfileRedirect /> },
                  { path: "/progress", element: <StudentProgressPage /> },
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

