/**
 * Next.js API route handler para SSE (Server-Sent Events).
 *
 * Proxy entre el frontend (`/api/rfp/events`) y el backend (`/rfp/events`)
 * que reenvía el stream SSE autenticado.
 *
 * Sin este handler, el frontend recibe un 404 porque no hay ruta Next.js
 * que sirva `/api/rfp/events` ni rewrite configurada en next.config.
 *
 * El backend retorna un StreamingResponse (text/event-stream) que requiere
 * JWT vía Authorization: Bearer. Este proxy reenvía el header de auth
 * y transmite el stream byte a byte.
 */

const BACKEND_URL = process.env.SUPPLIERS_API_URL ?? process.env.BACKEND_URL ?? "http://backend:8000";

function getForwardHeaders(request: Request): Record<string, string> {
  const headers: Record<string, string> = {};
  const auth = request.headers.get("authorization");
  if (auth) headers.authorization = auth;
  // Reenviar Last-Event-ID para replay de eventos perdidos
  const lastEventId = request.headers.get("last-event-id");
  if (lastEventId) headers["last-event-id"] = lastEventId;
  return headers;
}

export async function GET(request: Request): Promise<Response> {
  try {
    const upstream = await fetch(`${BACKEND_URL}/rfp/events`, {
      headers: { ...getForwardHeaders(request) },
      cache: "no-store",
    });

    if (!upstream.ok) {
      // Si el backend rechaza (ej. 401 Unauthorized), devolver error JSON
      const body = await upstream.arrayBuffer();
      return new Response(body, {
        status: upstream.status,
        headers: { "content-type": "application/json" },
      });
    }

    // Reenviar el stream SSE byte a byte
    const contentType = upstream.headers.get("content-type") ?? "text/event-stream";
    return new Response(upstream.body, {
      status: upstream.status,
      headers: {
        "content-type": contentType,
        "cache-control": "no-cache",
        "connection": "keep-alive",
        "x-accel-buffering": "no",
      },
    });
  } catch {
    return Response.json(
      { detail: "No se pudo contactar con la API de RFP para el stream SSE." },
      { status: 502 },
    );
  }
}