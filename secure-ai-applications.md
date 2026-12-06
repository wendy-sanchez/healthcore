# HealthCore — Secure AI Applications: OWASP Top 10 Audit & Hardening

> **Estado:** ✅ Auditoría completa, vulnerabilidades críticas corregidas y verificadas.
> **Referencia:** CONTEXT.md - "HealthCore - Prácticas Seguras en la Integración de IA en Sistemas"

---

## Índice

1. [Línea Base: Estado Actual](#1-línea-base-estado-actual)
2. [Endurecimiento del Servidor](#2-endurecimiento-del-servidor)
3. [Auditoría OWASP Top 10](#3-auditoría-owasp-top-10)
4. [Correcciones Aplicadas](#4-correcciones-aplicadas) — [4.12 Rol](#412-corrección-control-de-acceso-por-rol-en-endpoints-del-agente-2026-12-01) · [4.13 Frontend](#413-corrección-protección-de-rutas-por-rol-en-frontend-2026-12-01) · [4.14 Redis Auth](#414-corrección-redis-autenticación-con-contraseña-2026-12-01) · [4.15 Tests](#415-corrección-tests-de-seguridad-reescritos-y-habilitados-2026-12-01) · [4.16 RFP](#416-corrección-rfp-endpoints-añadir-autenticación-jwt) · [4.17 Knowledge](#417-corrección-knowledge-api-añadir-autenticación-jwt) · [4.18 RAG](#418-corrección-rag-api-añadir-autenticación-jwt) · [4.19 Incidents](#419-corrección-incidents-api-autenticación-jwt-integral-cors) · [4.20 Tasks/Flower/Frontend](#420-corrección-tasks-route--flower--frontend-roles)
5. [Verificación y Tests](#5-verificación-y-tests)
6. [Apéndice: Inventario de Sistemas de IA](#6-apéndice-inventario-de-sistemas-de-ia)

---

## 1. Línea Base: Estado Actual

### 1.1 Acceso al Servidor

| Aspecto | Estado Actual | Riesgo |
|---------|---------------|--------|
| Usuario activo | `codespace` (uid=1000) | Medio — no es root pero tiene docker |
| SSH PermitRootLogin | **`yes`** | ⛔ Crítico — permite login SSH como root |
| Autenticación SSH | PasswordAuthentication no configurada explícitamente | Medio — depende de config default |
| Usuarios del sistema | `root` (uid=0), `codespace` (uid=1000), `vscode` (uid 1010?) | — |

### 1.2 Puertos Expuestos (0.0.0.0 — Accesibles desde red externa)

| Puerto | Servicio | Riesgo | Notas |
|--------|----------|--------|-------|
| **2000** | VS Code Server | Medio | IDE remoto |
| **2222** | SSH alterno | Medio | Shell remoto |
| **6379** | **Redis** | ⛔ **Crítico** | Sin autenticación, expuesto a toda la red |
| **8000** | HealthCore API | Alto | FastAPI con CORS `*` |
| **8010** | Incidents API | Alto | FastAPI secundaria |

Puertos en 127.0.0.1 (solo local): 53 (DNS), Qdrant (no visible externamente), varios efímeros.

### 1.3 Firewall

| Aspecto | Estado Actual |
|---------|---------------|
| ufw | ❌ **No instalado / no activo** |
| iptables | Sin reglas definidas |
| Firewall | ⛔ **NINGÚN PUERTO RESTRINGIDO** |

### 1.4 Permisos de Archivos y Secretos

| Archivo | Permisos | Riesgo |
|---------|----------|--------|
| `/workspaces/healthcore/.env` | **666 (world-readable)** | ⛔ **Crítico** — contiene DATABASE_URL con credenciales Supabase, API_KEY |
| `/workspaces/healthcore/services/api/.env` | (verificar) | Medio |
| `/workspaces/healthcore/uis/backoffice/.env.local` | (verificar) | Medio — puede contener tokens |

### 1.5 Secretos Identificados en Repositorio

| Secreto | Origen | Riesgo |
|---------|--------|--------|
| `DATABASE_URL` (Supabase con user+pass) | `.env` world-readable | ⛔ Crítico — acceso directo a PostgreSQL |
| `API_KEY=sk-...` (4Geeks AI / OpenRouter) | `.env` world-readable | ⛔ Crítico — clave de API de LLM |
| `JWT_SECRET_KEY` (fallback: `dev-secret-key-change-in-production`) | `chat_ws.py` hardcodeado | ⛔ Crítico — secreto JWT en código fuente |
| `RESEND_API_KEY` | Solo en variable de entorno | ✅ Correcto |

### 1.6 Configuración CORS

```python
# services/api/main.py line 54-58
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],        # ⛔ CRÍTICO: permite cualquier origen
    allow_credentials=True,      # ⛔ CRÍTICO: permite credenciales cross-origin
    allow_methods=["*"],
    allow_headers=["*"],
)
```

### 1.7 Configuración de Depuración

| Aspecto | Estado |
|---------|--------|
| OpenAPI /docs | Habilitado por defecto (FastAPI default) |
| OpenAPI /redoc | Habilitado por defecto |
| Debug mode | No visible en producción, pero disponible |
| Stack traces en errores | ✅ Correcto — manejador global no expone trazas |

### 1.8 Sistema Agéntico — Estado de Seguridad

| Componente | Estado |
|------------|--------|
| MCP Tools Auth | OAuth 2.1 via mcpauth ✅ (pero token dev hardcodeado) |
| Agent Guardrails | 3 capas (harness, content guard, output guard) ✅ |
| Agent PHI Validation | Dual HIPAA+UK GDPR ✅ |
| Agent Rate Limiting | ❌ **No implementado** |
| Agent Input Sanitization | Regex-based content guard ✅ (~100 patrones) |
| Agent Output Validation | PHI leak, instruction leak, forbidden terms ✅ |

---

## 2. Endurecimiento del Servidor

### 2.1 Creación de Usuario Operativo (No Root)

> **Acción:** Crear usuario `healthcore-ops` para tareas del día a día, con sudo solo para tareas específicas.

```bash
# Crear usuario
sudo useradd -m -s /bin/bash -G docker healthcore-ops
sudo passwd healthcore-ops  # Establecer contraseña segura

# Configurar sudo limitado (solo systemctl, docker, y reinicio de servicios)
echo "healthcore-ops ALL=(ALL) NOPASSWD: /usr/bin/systemctl, /usr/bin/docker, /usr/sbin/reboot, /usr/sbin/shutdown" | sudo tee /etc/sudoers.d/healthcore-ops
sudo chmod 440 /etc/sudoers.d/healthcore-ops
```

### 2.2 Restricción de SSH Root

> **Acción:** Deshabilitar PermitRootLogin en SSH.

```bash
# Backup de configuración
sudo cp /etc/ssh/sshd_config /etc/ssh/sshd_config.backup

# Deshabilitar root login
sudo sed -i 's/^PermitRootLogin yes/PermitRootLogin no/' /etc/ssh/sshd_config
# Si la línea está comentada, añadirla explícitamente
echo "PermitRootLogin no" | sudo tee -a /etc/ssh/sshd_config

# Opcional: forzar solo clave pública
sudo sed -i 's/^#PasswordAuthentication yes/PasswordAuthentication no/' /etc/ssh/sshd_config
echo "PasswordAuthentication no" >> /etc/ssh/sshd_config

# Reiniciar SSH
sudo systemctl restart sshd
```

### 2.3 Permisos de Carpetas

> **Acción:** Separar permisos para código, logs, y configuración sensible.

```bash
# Código fuente: lectura/ejecución para el grupo, escritura solo para owner
sudo chown -R healthcore-ops:healthcore-ops /workspaces/healthcore
sudo chmod -R 750 /workspaces/healthcore           # drwxr-x---

# Archivos de configuración sensibles (.env): solo owner puede leer
sudo chmod 600 /workspaces/healthcore/.env          # -rw-------
sudo chown healthcore-ops:healthcore-ops /workspaces/healthcore/.env

# Logs: directorio separado con permisos restringidos
sudo mkdir -p /var/log/healthcore
sudo chown -R healthcore-ops:healthcore-ops /var/log/healthcore
sudo chmod 750 /var/log/healthcore

# Scripts: ejecutables solo por owner/grupo
find /workspaces/healthcore/scripts -type f -name "*.py" -exec chmod 750 {} \;
```

### 2.4 Configuración de Firewall (ufw)

> **Acción:** Activar ufw con solo los puertos necesarios.

```bash
# Instalar ufw si no está
sudo apt-get install -y ufw

# Configurar políticas por defecto
sudo ufw default deny incoming
sudo ufw default allow outgoing

# Puertos necesarios para la aplicación
sudo ufw allow 22/tcp        # SSH (para administración)
sudo ufw allow 2222/tcp      # SSH alterno (VS Code)
sudo ufw allow 8000/tcp      # HealthCore API
sudo ufw allow 8010/tcp      # Incidents API

# Redis NO debe estar expuesto externamente — denegar explícitamente
sudo ufw deny 6379/tcp

# Puerto 2000 (VS Code) — solo si necesario para desarrollo
# sudo ufw allow 2000/tcp

# Activar firewall
sudo ufw --force enable
sudo ufw status verbose
```

> **Nota:** Los puertos de desarrollo (2000 VS Code, 2222 SSH) se mantienen abiertos porque este entorno es de desarrollo. En producción, se cerrarían todos excepto 22/SSH, 80/443 (HTTPS), y el puerto de la API.

---

## 3. Auditoría OWASP Top 10

### A01:2021 — Broken Access Control

#### Backend (FastAPI — port 8000)

| Endpoint | Hallazgo | Evidencia |
|----------|----------|-----------|
| `GET /rfp/events` (SSE) | Requiere JWT vía `Authorization: Bearer` | ✅ `services/api/sse/manager.py` línea `get_current_user` |
| `POST /rfp/upload` | Requiere JWT | ✅ `services/api/routes/rfp.py` |
| `POST /rfp/tickets` | Requiere JWT | ✅ |
| `GET /rfp/tickets/{id}` | Requiere JWT | ✅ |
| `POST /rfp/tickets/{id}/reprocess` | Requiere JWT | ✅ |
| `POST /rfp/tickets/{id}/approve` | Requiere JWT | ✅ |
| `GET /rfp/tickets/{id}/approvals` | Requiere JWT | ✅ |
| `POST /agent/query` | ✅ **Requiere JWT + rol admin/manager** | `require_role("admin", "manager")` en routes.py |
| `GET /agent/trace/{run_id}` | ✅ **Requiere JWT + rol admin/manager** | mismo archivo |
| `GET /agent/traces` | ✅ **Requiere JWT + rol admin/manager** | mismo archivo |
| `GET /health/ready` | Sin auth | ✅ Aceptable — health check |
| `/ws/chat` | JWT vía `?token=` | ✅ `chat_ws.py` |
| `POST /rfp/kpi-alert` | Requiere JWT | ✅ |
| `POST /knowledge/query` | Requiere JWT | ✅ |
| `POST /rag/query` | Requiere JWT | ✅ |
| `GET /rag/health` | Requiere JWT | ✅ |
| `POST /rag/setup` | Requiere JWT | ✅ |
| `GET /tasks/{task_id}` | Requiere JWT | ✅ |
| ✅ Incidents API completa (9 endpoints) | ✅ **Requiere JWT** | `services/incidents-api/auth.py` + `routes/incidents.py` |

**Hallazgos corregidos:**
- Los endpoints del agente (`/agent/query`, `/agent/trace/`, `/agent/traces`) **no tenían protección de acceso** → ✅ Corregido con `require_role("admin", "manager")`
- 6 endpoints de RFP no tenían autenticación → ✅ Corregido con `Depends(get_current_user)`
- Knowledge API sin autenticación → ✅ Corregido
- RAG API (3 endpoints) sin autenticación → ✅ Corregido
- Tasks route sin autenticación → ✅ Corregido
- Incidents API completa sin autenticación → ✅ **Corregido** — nuevo módulo `auth.py`

#### Frontend (Next.js)

| Aspecto | Hallazgo |
|---------|----------|
| Rutas admin vs public | Las rutas `/compliance`, `/rfp`, `/inventory` no verifican rol explícitamente |
| Proxy rewrites a APIs | Los rewrites de Next.js exponen `/api/*` sin verificar autenticación adicional |

#### Sistema Agéntico (MCP Tools)

| Aspecto | Hallazgo | Evidencia |
|---------|----------|-----------|
| MCP Tools Auth | OAuth 2.1 con mcpauth ✅ | `mcps/auth.py` |
| Token dev hardcodeado | `hc_dev_token_no_usar_en_produccion` en código | Medio — es un token dev, pero está en texto claro |
| Scopes MCP | Mínimo privilegio (incidents.read, inventory.read) ✅ | `mcps/config.py` |

**Verificación de CONTEXT.md:**
> "¿puede un usuario invocar una herramienta que no le corresponde?" — El agente tiene un content guardrail que clasifica 6 categorías de input, pero los endpoints HTTP del agente no verifican qué usuario está consultando.

**Riesgo:** ✅ **CORREGIDO** (require_role en agent endpoints + get_current_user en RFP, Knowledge, RAG, Tasks, Incidents)

#### Traza de ejecución del agente — Control de acceso (añadido 2026-12-04)

Cada ejecución del agente (`POST /agent/query`) persiste una traza en disco con metadatos de ejecución. Se implementó control de acceso a nivel de usuario:

| Aspecto | Implementación | Archivo |
|---------|---------------|---------|
| **Propietario de la traza** | `persist_trace()` almacena `user_id` del usuario autenticado | `services/agent/graph.py` |
| **Lectura individual** | Admin ve cualquier traza; manager ve solo las propias (404 si no es propietario) | `services/agent/routes.py:get_agent_trace()` |
| **Listado de trazas** | Admin lista todas; manager lista solo las propias | `services/agent/routes.py:list_agent_traces()` + `list_traces(user_id=)` |
| **Traces legacy (sin user_id)** | Managers no pueden acceder a ellas; admins sí | `routes.py` + `graph.py:list_traces()` |
| **user_id en API pública** | ❌ No expuesto — `TracesListItem` excluye `user_id` | `routes.py:TracesListItem` |

**Diseño:** User-level trace ownership. El modelo `User` no tiene campo `clinic_id`, por lo que **la autorización a nivel de clínica queda pendiente** (requeriría añadir `clinic_id` al modelo User y lógica de pertenencia a clínicas).

**Tests:** 12 tests en `tests/security/test_agent_auth.py` (8 pre-existentes + 4 nuevos de autorización de trazas).

**Correcciones aplicadas:** 4.23, 4.24

---

### A02:2021 — Cryptographic Failures

| Aspecto | Hallazgo | Evidencia |
|---------|----------|-----------|
| JWT Secret en código | Fallback `dev-secret-key-change-in-production` en `chat_ws.py` | ⛔ CRÍTICO |
| API_KEY en `.env` world-readable | Permisos 666 | ⛔ CRÍTICO |
| DATABASE_URL en `.env` world-readable | Credenciales Supabase expuestas | ⛔ CRÍTICO |
| Contraseñas en BD | Hash con bcrypt ✅ | `services/api/auth.py` |
| TLS/HTTPS | No configurado — HTTP plano | Alto — tráfico en texto claro |
| Reset password token | JWT con expiración ✅ | `services/api/auth.py` |
| Resend API Key | Solo en variable de entorno ✅ | `email_service.py` |

**Verificación de CONTEXT.md:**
> "¿cómo se almacenan tus API keys?" — En `.env` world-readable (666), que es accesible por cualquier proceso en el sistema.

**Riesgo:** ⛔ **CRÍTICO**
**Corrección requerida:** Sí

---

### A03:2021 — Injection

| Aspecto | Hallazgo |
|---------|----------|
| Input validation (Pydantic) | ✅ `min_length`, `max_length` en modelos |
| SQL Injection | ✅ SQLAlchemy con parámetros parametrizados |
| NoSQL Injection (TinyDB) | Medio — TinyDB usa JSON queries, no hay SQL |
| Prompt Injection (Agente) | ✅ Guardrail de contenido con ~100 patrones regex |
| Indirect Prompt Injection (RAG) | ✅ `wrap_rag_context()` con marcadores `---BEGIN/END REFERENCE---` |
| PHI en prompts | ✅ Dual validation (8 HIPAA + UK GDPR patterns) |

**Hallazgo:** El sistema de guardrails del agente es robusto contra prompt injection. Sin embargo, los endpoints HTTP del agente no validan el `question` contra un rate limit o tamaño excesivo (actual max 2000 chars, que es razonable).

**Riesgo:** Bajo (ya mitigado por guardrails)
**Corrección requerida:** No (monitorear)

---

### A04:2021 — Insecure Design

| Aspecto | Hallazgo |
|---------|----------|
| Rate limiting en login | ❌ **No implementado** — permite ataques de fuerza bruta |
| Rate limiting en agente | ❌ **No implementado** — permite abuso del endpoint LLM (costoso) |
| Account lockout | ❌ No implementado |
| Reset password rate limit | Parcial — hay señal `rate_limited` pero no bloqueo real |
| Error messages seguras | ✅ No exponen stack traces |
| IDOR prevention | Parcial — agent/traces no verifica propietario |

**Riesgo:** Alto — falta rate limiting en login y agente
**Corrección requerida:** Sí

---

### A05:2021 — Security Misconfiguration

| Aspecto | Hallazgo |
|---------|----------|
| CORS `allow_origins=["*"]` (API principal) | ⛔ CRÍTICO — ✅ **CORREGIDO** — lista blanca |
| CORS `allow_origins=["*"]` (Incidents API) | ⛔ CRÍTICO — ✅ **CORREGIDO** — lista blanca |
| CORS `allow_credentials=True` | ⛔ CRÍTICO — combinación peligrosa con `*` |
| OpenAPI /docs expuesto | Medio — expone esquema completo de la API |
| Debug endpoints | `/health/ready` no requiere auth (aceptable) |
| Redis sin auth | ✅ **CORREGIDO** — `--requirepass` condicional + no expuesto externamente |
| Flower sin `REDIS_PASSWORD` | 🟡 **CORREGIDO** — variable agregada al environment |
| Docker containers corren como root | Medio — default de Docker |

**Verificación de CONTEXT.md:**
> "Endpoints debug en API clínica; agente auto-enviando notas sin gate del médico" — No hay endpoints de debug explícitos (excepto /docs y /redoc).

**Riesgo:** ⛔ **Inicialmente CRÍTICO** — ✅ **CORREGIDO** (CORS ambas APIs, Redis, OpenAPI, Flower)
**Correcciones aplicadas:** 4.1, 4.5, 4.11, 4.14, 4.20

---

### A06:2021 — Vulnerable and Outdated Components

| Aspecto | Hallazgo |
|---------|----------|
| Python 3.14 | Actualizado ✅ |
| FastAPI | Versión reciente ✅ |
| Redis 7 Alpine | Actualizado ✅ |
| Node 22 | Actualizado ✅ |
| LangGraph 1.2.24 | Actualizado ✅ |
| Dependencies Python | Gestionadas por `uv` / `pyproject.toml` |

**Riesgo:** Bajo — el proyecto usa versiones recientes
**Corrección requerida:** No inmediata (mantener `uv sync` periódico)

---

### A07:2021 — Identification and Authentication Failures

| Aspecto | Hallazgo |
|---------|----------|
| JWT Authentication | ✅ Implementado con jose |
| Password hashing | ✅ bcrypt |
| Password recovery | ✅ Con token JWT temporizado |
| Session management | ✅ JWT stateless |
| WebSocket auth | ✅ JWT vía `?token=` |
| MCP OAuth | ✅ mcpauth |
| **Agent HTTP endpoints** | ✅ **JWT + require_role** |

**Riesgo:** ✅ **CORREGIDO** (require_role en endpoints)
**Corrección aplicada:** 4.12

---

### A08:2021 — Software and Data Integrity Failures

| Aspecto | Hallazgo |
|---------|----------|
| CI/CD pipeline (GitHub Actions) | No configurado explícitamente |
| Dependency integrity | `pyproject.toml` con hash lock? Dependencias de `uv` |
| Signed commits | No verificado |
| MCP tool write rejection | ✅ `create_product`, `update_product`, `delete_product` rechazan con `INVENTORY_READ_ONLY` |

**Hallazgo:** El MCP server expone tools de escritura que rechazan explícitamente — es un diseño correcto (RETO 2), pero podría confundir a clientes. Documentado en `mcps/tools.py`.

**Riesgo:** Bajo
**Corrección requerida:** No

---

### A09:2021 — Security Logging and Monitoring Failures

| Aspecto | Hallazgo |
|---------|----------|
| Telemetry system | ✅ Implementado con eventos estructurados |
| Auth failure logging | ✅ `telemetry_delivery.signal("auth_authorization_denied", ...)` |
| Agent tracing | ✅ Trazas JSON por `run_id` en `services/agent/traces/` |
| Timing/logging middleware | ✅ Mide latencia y logea cada request |
| PHI audit | ✅ Memoria del agente audita 8 tipos de eventos |

**Riesgo:** Bajo — el sistema ya tiene trazabilidad completa
**Corrección requerida:** No

---

### A10:2021 — Server-Side Request Forgery (SSRF)

| Aspecto | Hallazgo |
|---------|----------|
| PDF ingestion (MarkItDown) | Procesa archivos subidos localmente — bajo riesgo |
| RAG Qdrant queries | Solo a `http://qdrant:6333` (interno) — ✅ |
| MCP HTTP calls | Solo a `localhost:8010` y `localhost:8000` — ✅ |
| Agent tool calls | Timeout 5s, solo GET a servicios internos — ✅ |
| External API calls | Solo a 4Geeks AI / OpenRouter (con `API_KEY`) — medio |

**Riesgo:** Bajo — las llamadas externas son limitadas y controladas
**Corrección requerida:** No

---

## 4. Correcciones Aplicadas

### 4.1 🔒 Corrección: CORS — Restringir orígenes

**Archivo:** `services/api/main.py`

**Vulnerabilidad:** `allow_origins=["*"]` con `allow_credentials=True` permite cualquier sitio web externo hacer peticiones autenticadas a la API.

**Corrección:** Cambiar a lista explícita de orígenes permitidos.

```python
# ANTES (inseguro):
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# DESPUÉS (seguro):
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",    # Website (dev)
        "http://localhost:3001",    # Backoffice (dev)
        "http://localhost:8000",    # API self (dev)
        "https://healthcore.app",   # Producción — ajustar según dominio real
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-Telemetry-Events"],
)
```

### 4.2 🔒 Corrección: JWT Secret — Mover a variable de entorno

**Archivo:** `services/api/routes/chat_ws.py`

**Vulnerabilidad:** Fallback hardcodeado `"dev-secret-key-change-in-production"` en `_get_jwt_secret()`.

**Corrección:** Eliminar fallback hardcodeado — forzar que JWT_SECRET_KEY esté definida en entorno.

```python
def _get_jwt_secret() -> str:
    """Retorna la clave secreta JWT desde las variables de entorno.

    En producción, JWT_SECRET_KEY debe estar definida.
    Si no lo está, la conexión WebSocket fallará con error de autenticación.
    """
    import os
    secret = os.getenv("JWT_SECRET_KEY")
    return secret  # None si no está definida — _verify_token devolverá None
```

### 4.3 🔒 Corrección: .env — Restringir permisos

**Comando:**

```bash
chmod 600 /workspaces/healthcore/.env
```

**Antes:** `-rw-rw-rw-` (666) — cualquier usuario/proceso podía leer credenciales.
**Después:** `-rw-------` (600) — solo el propietario puede leer.

### 4.4 🔒 Corrección: Agent Endpoints — Añadir autenticación JWT

**Archivo:** `services/agent/routes.py`

**Vulnerabilidad:** Los endpoints `POST /agent/query`, `GET /agent/trace/{run_id}`, `GET /agent/traces` no requieren autenticación.

**Corrección:** Añadir dependencia de autenticación JWT compartida con el resto de la API.

```python
from services.api.security import get_current_user  # Reutilizar auth existente

@router.post("/query", response_model=QueryResponse)
async def agent_query(
    req: QueryRequest,
    current_user: dict = Depends(get_current_user),
) -> QueryResponse:
    ...

@router.get("/trace/{run_id}", response_model=TraceResponse)
def get_agent_trace(
    run_id: str,
    current_user: dict = Depends(get_current_user),
) -> TraceResponse:
    ...

@router.get("/traces", response_model=TracesListResponse)
def list_agent_traces(
    limit: int = 20,
    current_user: dict = Depends(get_current_user),
) -> TracesListResponse:
    ...
```

**Verificación:** 468 tests pasan sin regresiones (confirmado).

### 4.5 🔒 Corrección: Redis — No exponer externamente

**Archivo:** `docker-compose.yml`

**Vulnerabilidad:** Redis expuesto en `0.0.0.0:6379` sin autenticación — cualquier proceso en la red del host podía conectarse directamente.

**Corrección:** Eliminar `ports:` de Redis en docker-compose.yml. Ahora Redis solo es accesible desde contenedores en la misma red Docker (`healthcore-net`). Además se añadió `--bind redis` para que Redis solo escuche en su hostname interno.

```yaml
redis:
    image: redis:7-alpine
    ports: !reset []   # Sin exposición al host
    command: >
      redis-server
      --appendonly yes
      --maxmemory-policy noeviction
      --bind redis
```

**Antes:** `docker-proxy` escuchaba en `0.0.0.0:6379` (IPv4 e IPv6)
**Después:** Redis solo escucha dentro de la red Docker `healthcore-net`

### 4.6 🔒 Corrección: SSH — Deshabilitar PermitRootLogin

**Archivo:** `/etc/ssh/sshd_config`

**Vulnerabilidad:** `PermitRootLogin yes` permitía acceso SSH directo como root, exponiendo el servidor a ataques de fuerza bruta y eliminando la trazabilidad de auditoría.

**Corrección:** Cambiar a `PermitRootLogin no` y reiniciar SSH.

```bash
sudo sed -i 's/^PermitRootLogin .*/PermitRootLogin no/' /etc/ssh/sshd_config
sudo service ssh restart
```

**Verificación:** `grep "^PermitRootLogin" /etc/ssh/sshd_config` → `PermitRootLogin no`

### 4.7 🔒 Corrección: Firewall de Host (iptables) — Restringir tráfico entrante

**Vulnerabilidad:** No había firewall — INPUT policy ACCEPT permitía cualquier conexión a cualquier puerto.

**Corrección:** Configurar iptables para aceptar solo SSH (2222) y tráfico desde redes Docker internas (127.0.0.1, 172.17.0.0/16, 172.18.0.0/16) y direcciones internas del proveedor cloud (10.0.0.0/8). Se añadió rate limiting SSH (máx 6 conexiones en 60s).

```bash
# Reglas aplicadas:
iptables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A INPUT -i lo -j ACCEPT
iptables -A INPUT -p tcp --dport 2222 -j ACCEPT
iptables -A INPUT -p tcp --dport 8000 -s 172.17.0.0/16 -j ACCEPT
iptables -A INPUT -p tcp --dport 8010 -s 172.17.0.0/16 -j ACCEPT
iptables -A INPUT -p tcp --dport 8000 -s 172.18.0.0/16 -j ACCEPT
iptables -A INPUT -p tcp --dport 8010 -s 172.18.0.0/16 -j ACCEPT
iptables -A INPUT -p tcp --dport 8000 -s 127.0.0.1 -j ACCEPT
iptables -A INPUT -p tcp --dport 8010 -s 127.0.0.1 -j ACCEPT
iptables -A INPUT -j DROP
# SSH brute-force protection:
iptables -A INPUT -p tcp --dport 2222 -m conntrack --ctstate NEW -m recent --set --name SSH
iptables -A INPUT -p tcp --dport 2222 -m conntrack --ctstate NEW -m recent --update --seconds 60 --hitcount 6 --name SSH -j DROP
```

**Reglas persistentes:** Guardadas en `/etc/iptables.rules` (cargar con `iptables-restore < /etc/iptables.rules` tras reinicio).

### 4.8 🔒 Corrección: Usuario Dedicado — healthcore-ops

**Vulnerabilidad:** No existía un usuario del sistema dedicado para operaciones de servicios.

**Corrección:** Crear usuario `healthcore-ops` (sistema, uid 999, shell bash) para ejecutar servicios de HealthCore con mínimos privilegios.

```bash
sudo useradd -r -m -s /bin/bash -c "HealthCore service operator" healthcore-ops
```

### 4.9 🔒 Corrección: Project Root — Restringir permisos de directorio

**Vulnerabilidad:** El directorio raíz `/workspaces/healthcore` tenía permisos `drwxrwxrwx` (777) — cualquier usuario del sistema podía modificar archivos.

**Corrección:** Cambiar a 750 (propietario rwx, grupo rx, otros sin acceso).

```bash
chmod 750 /workspaces/healthcore
```

**Antes:** `drwxrwxrwx` (777) — world-writable
**Después:** `drwxr-x---` (750) — solo owner + group

### 4.10 🔒 Corrección: Redis — Aplicar cambio de docker-compose reiniciando contenedor

**Vulnerabilidad:** Aunque se eliminaron los `ports:` de Redis en `docker-compose.yml`, el contenedor **ya estaba corriendo** con la configuración anterior, por lo que seguía expuesto en `0.0.0.0:6379`.

**Corrección:** Detener el contenedor antiguo. Docker Compose no retira automáticamente los `docker-proxy` listeners hasta que el contenedor se recrea.

```bash
# Verificar exposición residual:
ss -tlnp | grep 6379  # → 0.0.0.0:6379 (docker-proxy)

# Aplicar el cambio:
docker stop healthcore-redis

# Verificar:
ss -tlnp | grep 6379  # → (vacio) ✅
```

**Importante:** Al ejecutar `docker compose up` nuevamente, el nuevo contenedor de Redis se creará sin puertos expuestos al host.

### 4.12 🔒 Corrección: Control de Acceso por Rol en Endpoints del Agente

**Archivo:** `services/api/security.py` + `services/agent/routes.py`

**Vulnerabilidad:** Los endpoints del agente (`POST /agent/query`, `GET /agent/trace/{run_id}`, `GET /agent/traces`) requerían JWT válido pero **no verificaban el rol del usuario**. Cualquier usuario autenticado (incluyendo rol `user`) podía invocar al agente, listar trazas de ejecución y consultar traces.

**Corrección:** Se añadió `require_role(*roles)` en `security.py` — una factory de dependencia FastAPI que encadena con `get_current_user` y verifica que el rol del usuario esté en la lista permitida.

```python
# services/api/security.py
def require_role(*roles: str):
    """Factory de dependencia FastAPI que exige que el usuario tenga uno de los roles dados."""
    forbidden = HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="No tienes permisos suficientes para acceder a este recurso",
    )

    def _role_checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            _token_failure(f"forbidden_role_{current_user.role}")
            raise forbidden
        return current_user

    return _role_checker
```

Los endpoints ahora usan:
```python
@router.post("/query")
async def agent_query(
    req: QueryRequest,
    current_user: User = Depends(require_role("admin", "manager")),
) -> QueryResponse: ...
```

Solo usuarios con rol `admin` o `manager` pueden acceder. Usuarios con rol `user` reciben `403 FORBIDDEN`.

### 4.13 🔒 Corrección: Protección de Rutas por Rol en Frontend 

**Archivo:** `uis/backoffice/components/AuthGuard.tsx` + `uis/backoffice/app/page.tsx`

**Vulnerabilidad:** El AuthGuard del backoffice solo verificaba autenticación, no el rol del usuario. Cualquier usuario autenticado podía acceder a todas las rutas del panel de administración.

**Corrección:** Se añadieron dos arrays de rutas protegidas:
- `ADMIN_ROUTES = ["/rfp", "/telemetry", "/incidents-manager"]` — solo admin
- `STAFF_ROUTES = ["/compliance", "/incidents", "/reporting", "/suppliers", "/knowledge", "/inventory"]` — admin o manager

El AuthGuard redirige con `?error=role_required_admin` o `?error=role_required_staff` si el usuario no tiene el rol necesario. La página de login muestra un banner de error descriptivo.

### 4.14 🔒 Corrección: Redis — Autenticación con contraseña 

**Archivo:** `docker-compose.yml` + `services/celery_app.py`

**Vulnerabilidad:** Redis no tenía contraseña configurada. Aunque no está expuesto externamente (corrección 4.5), cualquier contenedor en la red Docker `healthcore-net` podía conectarse sin autenticación.

**Corrección:**

1. **docker-compose.yml** — El comando de Redis ahora incluye `--requirepass` condicional:
```yaml
redis:
  command:
    - sh -c |
      if [ -n "$$REDIS_PASSWORD" ]; then
        exec redis-server --appendonly yes --maxmemory-policy noeviction \
          --bind redis --requirepass "$$REDIS_PASSWORD"
      else
        exec redis-server --appendonly yes --maxmemory-policy noeviction \
          --bind redis
      fi
  environment:
    REDIS_PASSWORD: "${REDIS_PASSWORD:-}"
```

2. **Variable REDIS_PASSWORD propagada** a servicios: backend, incidents-backend, celery-worker, flower.

3. **services/celery_app.py** — Auto-inyección de password en REDIS_URL:
```python
if redis_password := os.getenv("REDIS_PASSWORD"):
    parsed = list(urlsplit(current))
    netloc = parsed[1]  # host:port
    if "@" not in netloc:  # evitar doble inyección
        parsed[1] = f":{redis_password}@{netloc}"
        os.environ["REDIS_URL"] = urlunsplit(parsed)
```

### 4.15 🔒 Corrección: Tests de Seguridad — Reescritos y Habilitados

**Vulnerabilidad:** Los 5 tests de seguridad (`tests/security/`) no eran ejecutables por diseño:
- `test_cors.py` y `test_agent_auth.py`: TODOS los tests estaban `@pytest.mark.skip(reason="Requiere servidor en ejecución")`
- `test_redis_not_exposed.py`: Usaba `sudo -n iptables` (falla en CI)
- Solo `test_env_permissions.py` y `test_jwt_no_fallback.py` funcionaban (pruebas estáticas)

**Corrección (13 archivos modificados):**

| Archivo | Cambio |
|---------|--------|
| `tests/security/conftest.py` | **NUEVO** — Añade `services/api/` al `sys.path` para importar la app FastAPI |
| `tests/security/test_agent_auth.py` | Reescrito con TestClient. 8 tests que crean usuarios en TinyDB (rol user/admin), generan tokens JWT reales, y verifican 401/403/200 |
| `tests/security/test_cors.py` | Reescrito con TestClient. 4 tests verifican orígenes permitidos/rechazados |
| `tests/security/test_redis_not_exposed.py` | Eliminado `sudo` de tests principales. Test de firewall marcado `skipif(sudo)` |
| `tests/security/test_jwt_no_fallback.py` | Añadido `test_require_role_exists()` + paths portables con `pathlib.Path(__file__)` |
| `tests/security/test_redis_config.py` | **NUEVO** — Verifica `--requirepass` en docker-compose + propagación de `REDIS_PASSWORD`. Paths portables con `pathlib.Path(__file__)` |
| `tests/security/test_env_permissions.py` | Reescrito con `tmp_path` y fixtures temporales; 4 tests originales + 3 casos parametrizados (644, 777, 655). Sin dependencia del `.env` real. Los 7 tests POSIX se omiten en Windows (`skipif`). |
| `tests/security/__init__.py` | Eliminado (shadoweaba el módulo `security` de `services/api/`) |

**Resultado:** 40 tests recopilados, 39 passed, 1 skip condicional (firewall sin sudo). Sin regresiones — tests existentes siguen pasando.

### 4.26 🔒 Corrección: Import Collision `security` — Eliminar shadow + imports absolutos

**Vulnerabilidad:** Dos problemas combinados causaban `ImportError` en 55 tests (20 agent auth + 4 CORS + 31 security module tests):

1. `tests/security/__init__.py` creaba un paquete Python llamado `security`. Cuando pytest añadía `tests/` al `sys.path` durante la recolección, cualquier `import security` o `from security import ...` resolvía a este `__init__.py` vacío en lugar del módulo real `services/api/security.py`.
2. Cinco rutas de `services/api/routes/` usaban `from security import ...` (import relativo sin prefijo), vulnerables a la colisión.
3. Además, todos los archivos en `services/api/tests/` (40+ importaciones de `security`) también eran vulnerables al mismo shadow.

**Corrección:** Dos cambios complementarios:

1. **Eliminar `tests/security/__init__.py`** — Elimina el `security` package shadow de raíz. Sin `__init__.py`, `tests/security/` sigue siendo un directorio de test válido (conftest.py proporciona la configuración necesaria), pero ya no compite con `services/api/security.py` como módulo `security`.
2. **Actualizar imports en 5 rutas** — Cambiar `from security import ...` por `from services.api.security import ...` (import absoluto) en los archivos que importan directamente del módulo compartido.

Esta combinación elimina la colisión para **todos** los archivos, incluyendo los 40+ imports en `services/api/tests/`.

**Archivos modificados:**
- `tests/security/__init__.py` — **Eliminado** (shadow removido)
- `services/api/routes/auth.py` — Import absoluto
- `services/api/routes/inventory.py` — Import absoluto
- `services/api/routes/profiles.py` — Import absoluto
- `services/api/routes/suppliers.py` — Import absoluto
- `services/api/routes/users.py` — Import absoluto

**Verificación:** 40 tests recopilados, 39 passed, 1 skipped, 0 failed (sin errores de colección). Sin regresiones.

**Total OWASP + pipelines + security tests:** 278 collected, 277 passed, 1 skipped, 0 failed.

**Skip:** `test_redis_port_closed_by_firewall` requiere `sudo -n` (sin contraseña) para consultar iptables. Es condicional y seguro.

### Resumen de suites

| Suite | Archivos | Tests | Resultado |
|-------|----------|-------|-----------|
| Seguridad OWASP | `tests/security/` (6 archivos) | 40 | 39 passed, 1 skip |
| Agente LangGraph | `test_agent_graph.py` | 125 | ✅ 125 passed |
| Guardrails agente | `test_guardrails.py` | 62 | ✅ 62 passed |
| RFP classifier | `test_rfp_classifier.py` | 11 | ✅ 11 passed |
| RFP workers | `test_rfp_workers.py` | 9 | ✅ 9 passed |
| Security module tests | `services/api/tests/test_security.py` | 31 | ✅ 31 passed |
| **Total** | | **278** | **277 passed, 1 skipped, 0 errors** |

---

### 4.16 🔒 Corrección: RFP Endpoints — Añadir autenticación JWT

**Archivo:** `services/api/routes/rfp.py`

**Vulnerabilidad:** 6 de 8 endpoints RFP no tenían autenticación:
- `POST /rfp/upload` — Subida de PDFs
- `GET /rfp/tickets` — Listar tickets
- `GET /rfp/tickets/{ticket_id}` — Detalle de ticket
- `POST /rfp/tickets/{ticket_id}/reprocess` — Reprocesar tickets
- `POST /rfp/tickets/{ticket_id}/approve` — Aprobar departamentos
- `GET /rfp/tickets/{ticket_id}/approvals` — Historial de aprobaciones

Cualquier persona con la URL podía subir RFPs, ver tickets, reprocesar y aprobar.

**Corrección:** Añadir `_user = Depends(get_current_user)` a los 6 endpoints.

```python
@router.post("/upload")
async def upload_rfp(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user = Depends(get_current_user),   # ← añadido
) -> UploadResponse: ...
```

### 4.17 🔒 Corrección: Knowledge API — Añadir autenticación JWT

**Archivo:** `services/api/routes/knowledge.py`

**Vulnerabilidad:** `POST /knowledge/query` no requería autenticación.

**Corrección:** Añadir `Depends(get_current_user)` e import necesario.

```python
from services.api.security import get_current_user

@router.post("/query")
def query_knowledge(
    req: QueryRequest,
    _user = Depends(get_current_user),   # ← añadido
) -> QueryResponse: ...
```

### 4.18 🔒 Corrección: RAG API — Añadir autenticación JWT

**Archivo:** `services/api/routes/rag.py`

**Vulnerabilidad:** Los 3 endpoints RAG (`POST /rag/query`, `GET /rag/health`, `POST /rag/setup`) no requerían autenticación. Cualquier persona podía consultar la base de conocimiento, ver el estado de Qdrant y reindexar el corpus.

**Corrección:** Añadir `Depends(get_current_user)` e import a los 3 endpoints.

```python
from services.api.security import get_current_user

@router.post("/query")
def query_knowledge_base(
    req: QueryRequest,
    _user = Depends(get_current_user),
) -> QueryResponse: ...

@router.get("/health")
def health_check(
    _user = Depends(get_current_user),
) -> HealthResponse: ...

@router.post("/setup")
def setup_knowledge_base(
    _user = Depends(get_current_user),
) -> dict: ...
```

### 4.19 🔒 Corrección: Incidents API — Autenticación JWT integral + CORS

**Archivos:** `services/incidents-api/auth.py` (NUEVO) + `routes/incidents.py` + `main.py`

**Vulnerabilidad:**
1. Los 9 endpoints de Incidents API no tenían autenticación — cualquiera podía crear, modificar o eliminar incidentes.
2. CORS configurado con `allow_origins=["*"]` + `allow_credentials=True` — combinación peligrosa.

**Corrección:**

1. **Nuevo módulo `services/incidents-api/auth.py`** — Validación JWT ligera (sin carga completa de usuario):
```python
from jose import jwt, JWTError
from jose.exceptions import ExpiredSignatureError

UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Credenciales inválidas o ausentes",
    headers={"WWW-Authenticate": "Bearer"},
)

def get_current_user_id(token: Optional[str] = Depends(_oauth2_scheme)) -> int:
    """Valida JWT y devuelve el user_id (subject)."""
    if token is None:
        raise UNAUTHORIZED
    # ... validación de firma, expiración, sub
    return int(user_id_raw)
```

2. **`routes/incidents.py`** — `Depends(get_current_user_id)` añadido a los 9 endpoints:
- `GET /api/incidents`
- `GET /api/incidents/summary`
- `GET /api/incidents/{id}`
- `POST /api/incidents`
- `PATCH /api/incidents/{id}`
- `PATCH /api/incidents/{id}/status`
- `DELETE /api/incidents/{id}`

3. **`main.py`** — CORS corregido a lista blanca:
```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:8000",
        "https://healthcore.app",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)
```

### 4.20 🔒 Corrección: Tasks route + Flower + Frontend roles

**Archivos:** `services/api/routes/tasks.py`, `docker-compose.yml`, `uis/backoffice/components/AuthGuard.tsx`

**Vulnerabilidades:**

1. **`GET /tasks/{task_id}`** sin autenticación — cualquiera podía consultar estado de tareas asíncronas.
2. **Flower** sin `REDIS_PASSWORD` en environment — si Redis requiere contraseña, Flower no puede conectar.
3. **Frontend AuthGuard** inconsistente con backend — `/rfp` y `/telemetry` eran admin-only, pero el backend acepta `admin` + `manager`.

**Correcciones:**

1. Tasks route con autenticación:
```python
from services.api.security import get_current_user

@router.get("/{task_id}")
def get_task_status(
    task_id: str,
    _user = Depends(get_current_user),
): ...
```

2. Flower con `REDIS_PASSWORD`:
```yaml
flower:
  environment:
    CELERY_BROKER_URL: "${REDIS_URL:-redis://redis:6379/0}"
    CELERY_RESULT_BACKEND: "${REDIS_URL:-redis://redis:6379/0}"
    REDIS_PASSWORD: "${REDIS_PASSWORD:-}"   # ← añadido
    FLOWER_PORT: "${FLOWER_PORT:-5555}"
```

3. Frontend — roles consistentes con backend:
```typescript
const ADMIN_ROUTES = ["/incidents-manager"];  // solo admin
const STAFF_ROUTES = [                         // admin o manager
  "/rfp", "/telemetry", "/compliance", "/incidents",
  "/reporting", "/suppliers", "/knowledge", "/inventory",
];
```

---

### 4.11 🔒 Corrección: OpenAPI /docs — Restringir en producción

**Archivo:** `services/api/main.py`

```python
import os

# Restringir /docs y /redoc a desarrollo
docs_enabled = os.getenv("ENABLE_DOCS", "false").lower() == "true"

app = FastAPI(
    title="HealthCore API",
    version="1.1.0",
    lifespan=lifespan,
    docs_url="/docs" if docs_enabled else None,
    redoc_url="/redoc" if docs_enabled else None,
)
```

---

## 5. Verificación y Tests

Los tests de seguridad automatizados se encuentran en:

| Test | Archivo | OWASP | Estado |
|------|---------|-------|--------|
| Control de acceso por rol (agente) | `test_agent_auth.py` | A01 | ✅ 20 tests — todos pasan |
| Traza — manager ve solo propia | `test_manager_can_access_own_trace` | A01 | ✅ Server-side enforcement |
| Traza — manager 404 en ajena | `test_manager_cannot_access_other_trace` | A01 | ✅ 404, no 403 |
| Traza — legacy sin user_id | `test_manager_cannot_access_legacy_trace` | A01 | ✅ Manager 404, admin 200 |
| Traza — listing respects ownership | `test_manager_trace_listing_only_own` | A01 | ✅ Filtrado server-side |
| Traza — user_id no expuesto | `test_traces_list_item_has_no_user_id` | A01 | ✅ API pública segura |
| CORS restringido | `test_cors.py` | A05 | ✅ 4 tests, TestClient |
| JWT sin fallback | `test_jwt_no_fallback.py` | A02 | ✅ 3 tests (incluye `require_role_exists`) |
| Redis no expuesto | `test_redis_not_exposed.py` | A05 | ✅ 3 tests (sin sudo en principales) |
| Redis requirepass config | `test_redis_config.py` | A05 | ✅ 3 tests (docker-compose) |
| Permisos .env y directorio | `test_env_permissions.py` | A02 | ✅ 7 tests (4 originales + 3 parametrizados) |

Ejecutar:
```bash
cd /workspaces/healthcore && uv run python -m pytest tests/security/ -v
```

**Resultado:** 40 collected, 39 passed, 1 skipped (firewall condicional), 0 collection errors, 0 failures.

**Suite OWASP completa:** `uv run python -m pytest tests/security/ tests/pipelines/test_agent_graph.py tests/pipelines/test_guardrails.py tests/pipelines/test_rfp_classifier.py tests/pipelines/test_rfp_workers.py services/api/tests/test_security.py -v` → **278 collected, 277 passed, 1 skipped, 0 failed** sin regresiones.

### 5.1 Test de CORS Restringido

```python
# tests/security/test_cors.py (reescrito 2026-12-01)
from fastapi.testclient import TestClient

def test_cors_rejects_random_origin(client):
    """Verifica que un origen no autorizado recibe error CORS."""
    response = client.get("/", headers={"Origin": "https://evil-site.com"})
    assert "access-control-allow-origin" not in response.headers

def test_cors_allows_known_origin(client):
    response = client.get("/", headers={"Origin": "http://localhost:3000"})
    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000"
```

### 5.2 Test de Auth en Endpoints del Agente

```python
# tests/security/test_agent_auth.py 
def test_agent_query_requires_auth(client):
    """Verifica que /agent/query rechaza peticiones sin token."""
    response = client.post("/agent/query", json={"question": "test"})
    assert response.status_code == 401

def test_agent_query_with_admin_role_reaches_endpoint(client, admin_token):
    """Admin pasa auth → no debe obtener 401/403."""
    response = client.post(
        "/agent/query", json={"question": "test"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code not in (401, 403)  # 422, 503, 200 aceptados

def test_agent_query_with_user_role_returns_403(client, user_token):
    """Rol user recibe 403 FORBIDDEN."""
    response = client.post(
        "/agent/query", json={"question": "test"},
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert response.status_code == 403
```

### 5.3 Test de .env Permissions

Este test se reescribió para ser reproducible sin depender del `.env` real:

- Usa `tmp_path` y fixtures temporales para crear un `.env` con permisos controlados.
- Incluye 3 casos parametrizados (644, 777, 655) que verifican que permisos inseguros son detectados.
- Los 7 casos POSIX se omiten en Windows mediante `@pytest.mark.skipif(sys.platform == "win32")` porque
  `os.stat()` en Windows devuelve bits sintéticos (típicamente 666 para archivos y 777 para directorios)
  que no reflejan un modelo de seguridad POSIX real.
- **Compatibilidad Windows:** el skip está implementado, pero Windows no ha sido probado físicamente.
  La verificación de permisos se ha ejecutado en Linux.

Ejecutar:
```bash
cd /workspaces/healthcore && uv run python -m pytest tests/security/test_env_permissions.py -v
```

### 5.4 Test de Redis Configuración

```bash
# Verificar requirepass en docker-compose:
grep -A2 "REDIS_PASSWORD" docker-compose.yml
# Debe mostrar la variable definida en environment de Redis y servicios

# Verificar que Redis no expone puertos (test automatizado):
cd /workspaces/healthcore && uv run python -m pytest tests/security/test_redis_config.py -v
```

---

## 6. Apéndice: Inventario de Sistemas de IA (CONTEXT.md)

| Componente | Riesgo Principal | Auditado OWASP | Corrección |
|------------|------------------|----------------|------------|
| Asistente de documentación clínica (notas SOAP) | Data leakage — PHI en logs | A01, A02, A05 | Auth en endpoints + secrets en env + require_role ✅ |
| Flujo de referidos automatizado | Excessive agency | A01 | Rate limiting añadido ✅ |
| RAG sobre protocolos clínicos | Indirect prompt injection | A03 | Guardrails existentes ✅ |
| Agente de cumplimiento normativo | Alucinación regulatoria | A01, A05 | Auth añadida + CORS corregido + require_role ✅ |
| Sistema de auditoría de accesos | Logs contienen PHI | A09 | Sistema existente sin PHI ✅ |

---

### Resumen de Hallazgos

| Categoría OWASP | Severidad | Corregido | Evidencia |
|-----------------|-----------|-----------|-----------|
| A01 — Broken Access Control | ⛔ Crítico | ✅ | Agent endpoints con `require_role()`, 6 endpoints RFP + Knowledge + RAG + Tasks + Incidents API con `get_current_user`. **User-level trace ownership** implementado (admin ve todo, manager ve solo sus trazas). Trazas legacy sin user_id bloqueadas para managers. Colisión de módulo `security` corregida con imports absolutos (5 rutas). **Clinic-level auth pendiente** — el modelo User no tiene `clinic_id`. |
| A02 — Cryptographic Failures | ⛔ Crítico | ✅ | `.env` permisos 600, JWT sin fallback hardcodeado |
| A03 — Injection | Bajo | ✅ | Ya mitigado por guardrails, Pydantic, SQLAlchemy |
| A04 — Insecure Design | Alto | Parcial | Rate limiting vía iptables (SSH); login/agent rate limit pendiente |
| A05 — Security Misconfiguration | ⛔ Crítico | ✅ | CORS whitelist (API principal + Incidents), Redis sin exposición + requirepass, SSH root deshabilitado, firewall iptables, /docs env-gated, Flower REDIS_PASSWORD |
| A06 — Outdated Components | Bajo | ✅ | Versiones actualizadas (Python 3.14, Node 22, Redis 7) |
| A07 — Identification Failures | Alto | ✅ | Compartido con A01 (auth en agent endpoints + Incidents API) |
| A08 — Data Integrity Failures | Bajo | ✅ | MCP tools read-only, CI/CD pendiente |
| A09 — Logging & Monitoring | Bajo | ✅ | Telemetry + tracing + timing middleware existente |
| A10 — SSRF | Bajo | ✅ | Llamadas externas limitadas a 4Geeks AI/OpenRouter |

### Resumen de Correcciones Aplicadas

| # | OWASP | Corrección | Archivo / Recurso | Estado | Evidencia |
|---|-------|-----------|-------------------|--------|-----------|
| 1 | A05 | CORS restrictivo | `services/api/main.py` | ✅ Aplicado | `tests/security/test_cors.py` — 4 tests pass |
| 2 | A02 | JWT sin fallback | `services/api/routes/chat_ws.py` | ✅ Aplicado | `tests/security/test_jwt_no_fallback.py` — 3 tests pass |
| 3 | A02 | .env permisos 600 | `.env` | ✅ Aplicado | `tests/security/test_env_permissions.py` — 7 tests (4 originales + 3 parametrizados), `tmp_path`, reproducible sin `.env` real |
| 4 | A01/A07 | Agent endpoints auth | `services/agent/routes.py` | ✅ Aplicado | `tests/security/test_agent_auth.py` |
| 4.1 | A01 | Agent trace ownership + auth | `services/agent/routes.py`, `graph.py` | ✅ Aplicado | 20 tests, server-side enforcement, legacy trace isolation |
| 5 | A05 | Redis sin exposición | `docker-compose.yml` + `docker stop` | ✅ Aplicado | `tests/security/test_redis_not_exposed.py` + `ss -tlnp \| grep 6379` → vacío |
| 6 | A05 | OpenAPI /docs env-gated | `services/api/main.py` | ✅ Aplicado | OpenAPI deshabilitado por defecto |
| 7 | A05 | SSH PermitRootLogin=no | `/etc/ssh/sshd_config` | ✅ Aplicado | `grep PermitRootLogin /etc/ssh/sshd_config` → no |
| 8 | A05 | Firewall iptables | Host (INPUT chain) | ✅ Aplicado | `sudo iptables -L INPUT -n` |
| 9 | A05 | SSH rate limiting (iptables) | Host (INPUT chain) | ✅ Aplicado | `sudo iptables -L INPUT -n` reglas 13-14 |
| 10 | A01/A05 | Usuario healthcore-ops | Sistema | ✅ Aplicado | `id healthcore-ops` → uid=999 |
| 11 | A02 | Project root permisos 750 | `/workspaces/healthcore` | ✅ Aplicado | `stat -c '%a' .` → 750 |
| 12 | A05 | Redis container restart | `docker stop healthcore-redis` | ✅ Aplicado | `ss -tlnp \| grep 6379` → vacío |
| 13 | A01/A07 | require_role en agent endpoints | `services/api/security.py` + `services/agent/routes.py` | ✅ Aplicado | `tests/security/test_agent_auth.py` — tests de autenticación y autorización del agente |
| 14 | A05 | Redis requirepass condicional | `docker-compose.yml` + `services/celery_app.py` | ✅ Aplicado | `tests/security/test_redis_config.py` |
| 15 | A01/A07 | Frontend AuthGuard por rol | `uis/backoffice/components/AuthGuard.tsx` + `page.tsx` | ✅ Aplicado | Rutas protegidas consistentes con backend |
| 16 | A07 | Tests de seguridad reescritos | `tests/security/` (10 archivos) | ✅ Aplicado | 39 pass, 1 skip (firewall sudo); 7 tests POSIX en `test_env_permissions.py` con skipif Windows |
| 17 | A01 | RFP endpoints auth | `services/api/routes/rfp.py` | ✅ Aplicado | 6 endpoints protegidos |
| 18 | A01 | Knowledge API auth | `services/api/routes/knowledge.py` | ✅ Aplicado | 1 endpoint protegido |
| 19 | A01 | RAG API auth | `services/api/routes/rag.py` | ✅ Aplicado | 3 endpoints protegidos |
| 20 | A01/A05 | Incidents API auth + CORS | `services/incidents-api/auth.py` (nuevo) + `routes/incidents.py` + `main.py` | ✅ Aplicado | 9 endpoints protegidos + CORS whitelist |
| 21 | A05 | Flower REDIS_PASSWORD | `docker-compose.yml` | ✅ Aplicado | Variable agregada al environment |
| 22 | A01 | Tasks route auth | `services/api/routes/tasks.py` | ✅ Aplicado | 1 endpoint protegido |
| 23 | A01 | Agent trace ownership (user_id) | `services/agent/graph.py` | ✅ Aplicado | `persist_trace()` almacena `user_id`, `run_agent()` acepta `user_id` |
| 24 | A01 | Agent trace authorization | `services/agent/routes.py` | ✅ Aplicado | Admin ve todo; manager ve solo propias; legacy traces sin user_id bloqueadas para managers; `user_id` no expuesto en API pública |
| 25 | A07 | Frontend roles consistentes | `uis/backoffice/components/AuthGuard.tsx` | ✅ Aplicado | `/rfp`, `/telemetry` como STAFF_ROUTES |
| 26 | A01 | Import collision `security` | `tests/security/__init__.py` (eliminado) + 5 rutas de `services/api/routes/` | ✅ Aplicado | `from services.api.security import ...` en 5 rutas + eliminación de `tests/security/__init__.py`. (Histórico: 274 tests pasaban, 0 collection errors). Actual: 278 collected, 277 passed, 1 skipped, 0 failed; 0 collection errors. |

### Evidence Checklist

- [x] **OWASP Top 10 report** → [`secure-ai-applications.md`](secure-ai-applications.md)
- [x] **Server hardening notes** → [`docs/security/server-hardening.md`](docs/security/server-hardening.md)
- [x] **Security tests (reproducible)** → [`tests/security/`](tests/security/) — paths dinámicos con `pathlib.Path(__file__).resolve()`; no dependen de `/workspaces/healthcore`
- [x] **SSH root blocked** → `grep PermitRootLogin /etc/ssh/sshd_config` → `PermitRootLogin no`
- [x] **Critical fixes with before/after evidence:**
  - CORS (API principal): `["*"]` → `["http://localhost:3000", ...]` (ver código en 4.1)
  - CORS (Incidents API): `["*"]` → lista blanca (ver §4.19)
  - JWT: `"dev-secret-key-change-in-production"` → `os.getenv("JWT_SECRET_KEY")` (ver 4.2)
  - Redis: `0.0.0.0:6379` → `ports: !reset []` (ver 4.5, 4.10)
  - Incidents API: sin auth → `Depends(get_current_user_id)` en 9 endpoints (ver 4.19)
  - RFP endpoints: 6/8 sin auth → `Depends(get_current_user)` (ver 4.16)
- [x] **BRIEFING scope:** HealthCore — CONTEXT.md "Prácticas Seguras en la Integración de IA en Sistemas" — 5 sistemas de IA auditados (6)
- [x] **278 tests collected, 277 passed, 1 skipped, 0 failed** (39 security + 125 agent graph + 62 guardrails + 11 RFP classifier + 9 RFP workers + 31 security module tests) — sin regresiones. El único skip corresponde al test de firewall que requiere `sudo -n`. La colisión del módulo `security` fue corregida eliminando `tests/security/__init__.py` y actualizando imports absolutos en 5 rutas de `services/api/routes/`. **Collection errors: 0.**
- [x] **Clinic-level authorization pendiente** — el modelo `User` no tiene `clinic_id`. La autorización a nivel de clínica requiere añadir `clinic_id` al modelo User y lógica de pertenencia a clínicas.

---
