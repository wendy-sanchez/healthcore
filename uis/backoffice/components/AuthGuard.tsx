"use client";

import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { useAuth } from "@/lib/AuthContext";

/** Rutas públicas que no requieren autenticación. */
const PUBLIC_ROUTES = ["/login", "/register", "/forgot-password", "/reset-password"];

/**
 * Rutas que requieren rol de administrador.
 * Usuarios con rol 'user' o 'manager' serán redirigidos al dashboard.
 */
const ADMIN_ROUTES = ["/incidents-manager"];

/**
 * Rutas que requieren al menos rol de manager o admin.
 * Coincide con require_role("admin", "manager") en el backend.
 */
const STAFF_ROUTES = [
  "/rfp",
  "/telemetry",
  "/compliance",
  "/incidents",
  "/reporting",
  "/suppliers",
  "/knowledge",
  "/inventory",
];

const ALL_RESTRICTED_ROUTES = [...ADMIN_ROUTES, ...STAFF_ROUTES];

interface AuthGuardProps {
  children: React.ReactNode;
}

/**
 * Componente que protege las rutas del backoffice.
 *
 * 1. Si el usuario no está autenticado (no hay token) y la ruta no es pública,
 *    redirige a /login.
 * 2. Si el usuario está autenticado pero su rol no es suficiente para la ruta,
 *    redirige al dashboard con un mensaje.
 * 3. Mientras verifica la sesión muestra un spinner de carga.
 */
export default function AuthGuard({ children }: AuthGuardProps) {
  const { user, loading } = useAuth();
  const pathname = usePathname();
  const router = useRouter();

  const isPublic = PUBLIC_ROUTES.some(
    (route) => pathname === route || pathname.startsWith(route + "/"),
  );

  const requiresAdmin = ADMIN_ROUTES.some(
    (route) => pathname === route || pathname.startsWith(route + "/"),
  );

  const requiresStaff = STAFF_ROUTES.some(
    (route) => pathname === route || pathname.startsWith(route + "/"),
  );

  useEffect(() => {
    if (loading) return;

    if (!user && !isPublic) {
      router.replace("/login");
      return;
    }

    // Si el usuario está autenticado en una ruta pública, redirigir al dashboard
    if (user && isPublic) {
      router.replace("/");
      return;
    }

    // Verificar rol para rutas restringidas
    if (user && requiresAdmin && user.role !== "admin") {
      router.replace("/?error=role_required_admin");
      return;
    }

    if (user && requiresStaff && user.role === "user") {
      router.replace("/?error=role_required_staff");
      return;
    }
  }, [user, loading, isPublic, requiresAdmin, requiresStaff, router]);

  // Mostrar pantalla de carga mientras se verifica el token
  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-100">
        <div className="text-center">
          <div className="h-8 w-8 animate-spin rounded-full border-4 border-sky-600 border-t-transparent" />
          <p className="mt-3 text-sm text-slate-500">Verificando sesión...</p>
        </div>
      </div>
    );
  }

  // Si la ruta es pública y el usuario está autenticado, no renderizar nada
  if (isPublic && user) {
    return null;
  }

  // Si no hay usuario y la ruta no es pública, no renderizar nada
  if (!user && !isPublic) {
    return null;
  }

  // Si el usuario no tiene rol suficiente, no renderizar nada
  if (user && requiresAdmin && user.role !== "admin") {
    return null;
  }

  if (user && requiresStaff && user.role === "user") {
    return null;
  }

  return <>{children}</>;
}