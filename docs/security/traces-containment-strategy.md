# Estrategia de Contención de Trazas (Traces Containment Strategy)

> **Contexto:** El sistema HealthCore genera trazas de procesamiento (archivos `.json`) en `services/agent/traces/` durante la ejecución de flujos de agente. Este documento define la estrategia para contener, proteger y retener estas trazas de acuerdo con los requisitos de NIST AI RMF y regulaciones aplicables (HIPAA, GDPR, UK GDPR).

---

## 1. Alcance

| Elemento | Descripción |
|---|---|
| **Ubicación** | `services/agent/traces/` (≈ 799 archivos JSON históricos) |
| **Contenido** | Trazas de ejecución del agente LangGraph: prompts enviados al LLM, respuestas generadas, resultados de clasificación, referencias a documentos RAG |
| **Riesgo** | Las trazas pueden contener PHI/PII que el usuario introdujo en consultas, así como metadatos de sesión (user_id, tenant, timestamp) |

---

## 2. Principios de Contención

1. **Preservación histórica — No modificar trazas existentes.** Las 799 trazas históricas en `services/agent/traces/` NO deben ser alteradas, eliminadas ni modificadas. Su integridad es necesaria para auditoría forense y trazabilidad retrospectiva.

2. **Control de acceso — Solo personal autorizado.** El directorio `services/agent/traces/` debe estar protegido mediante controles de acceso del sistema de archivos. En producción, este directorio debe ser legible únicamente por el usuario del servicio (`healthcore-api`) y el equipo de operaciones de seguridad.

3. **Retención por tiempo limitado.** Las trazas deben ser retenidas por un período mínimo de 90 días para cumplir con requisitos de auditoría, y ser purgadas automáticamente después de 365 días mediante un cron job (TBD).

4. **No exponer en APIs.** Ningún endpoint debe permitir descargar o consultar directamente las trazas almacenadas. El acceso debe realizarse exclusivamente a través de logs estructurados (telemetría en Supabase) con anonimización de PHI.

---

## 3. Medidas de Contención — Implementadas y Planificadas

| Control | Estado | Detalle |
|---|---|---|
| **Guardrails de entrada** ✅ Implementado | `content_guard.classify_input_scope()` bloquea PHI y jailbreak antes de que lleguen al agente, reduciendo PHI en trazas | `services/agent/guardrails/content_guard.py` |
| **Guardrails de salida** ✅ Implementado | `output_guard.validate_output()` bloquea respuestas que contengan PHI, instrucciones internas o formato inválido | `services/agent/guardrails/output_guard.py` |
| **Anonimización en telemetría** ⏳ Pendiente | La telemetría enviada a Supabase debe anonimizar user_id y tenant antes de almacenar | `demo_telemetry_storage.py` |
| **Cifrado en reposo** ⏳ Pendiente | Cifrado a nivel de sistema de archivos (LUKS/encryption at rest) para el volumen donde reside `services/agent/traces/` | Infraestructura |
| **Rotación y purga automática** ⏳ Pendiente | Script `scripts/rotate_traces.py` para purgar trazas > 365 días y comprimir trazas > 90 días | Pendiente de desarrollo |
| **Monitoreo de acceso** ⏳ Pendiente | Auditoría de accesos al directorio de trazas mediante `auditd` o similar | Pendiente de implementación |

---

## 4. Flujo de Contención de Trazas

```
Usuario → [Input Guardrail] → Agente LangGraph → [Output Guardrail] → Respuesta
                                ↓
                            Traza JSON
                                ↓
                      [ Control de Acceso ]
                                ↓
                          [ Retención 90-365d ]
                                ↓
                          [ Purga Automática ]
```

Las trazas se generan **después** de los input guardrails pero **antes** de los output guardrails. Esto significa que:
- PHI en **input** es bloqueada por `content_guard` antes de llegar al agente, por lo que las trazas no contendrán PHI de entrada.
- PHI en **output** es bloqueada por `output_guard` después de la generación, pero la traza contendrá la respuesta generada que fue bloqueada.

**Riesgo residual:** Si un atacante logra eludir los guardrails de entrada (ej. mediante un jailbreak sofisticado), la traza podría contener PHI. Este riesgo se mitiga mediante:
- Defensa en profundidad (guardrails + rate limiting + aprobación humana).
- Monitoreo de accesos al directorio de trazas.

---

## 5. Checklist de Cumplimiento NIST AI RMF

| ID | Práctica | Estado |
|---|---|---|
| GV.SC-01 | Inventario de proveedores | ✅ Documentado |
| GV.SC-02 | Requisitos contractuales | ✅ Documentado |
| GV.SC-03 | Verificación contractual | ✅ Documentado |
| GV.SC-04 | Notificación de incidentes desde proveedores | ✅ Documentado |
| PR.AC-01 | Control de acceso a activos (trazas) | ⏳ Pendiente (cifrado + ACLs) |
| PR.DS-01 | Protección de datos en reposo | ⏳ Pendiente (cifrado en reposo) |
| PR.DS-02 | Protección de datos en tránsito | ✅ Implementado (HTTPS + WSS) |
| CP.RD-01 | Monitoreo continuo | ⏳ Pendiente (auditoría de acceso) |

---

## 6. Procedimiento para Incidentes de Seguridad

Si se detecta un acceso no autorizado al directorio de trazas:

1. **Contener:** Rotar credenciales de acceso y bloquear la IP/identidad del atacante.
2. **Analizar:** Revisar los logs de acceso (`auditd`) para determinar el alcance de la filtración.
3. **Notificar:** Enviar notificación al DPO (Data Protection Officer) si se confirma exposición de PHI (requisito HIPAA/GDPR).
4. **Remediar:** Implementar medidas adicionales de contención (ej. cifrado, segmentación de red).

---

*Última actualización: 2025-07-14*
*Responsable: Senior AI Security Engineer — NIST AI RMF Compliance*
