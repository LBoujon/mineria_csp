"""Cliente ligero para NVIDIA NIM (compatible con OpenAI Chat Completions).

Dos niveles:
  - rápido  (NVIDIA_MODEL):        filtra todos los registros.
  - intensivo (NVIDIA_VERIFY_MODEL): revisa solo los candidatos del rápido.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

from collectors import RawRecord

DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
DEFAULT_VERIFY_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"

SYSTEM_PROMPT = """Eres un cristalógrafo experto en difracción de polvo (PXRD) y predicción de estructuras (CSP).
Se te da un registro científico (Zenodo, Europe PMC u OpenAlex) con título, resumen, ficheros y, si existen, fragmentos del texto completo.
Tu tarea: decidir si es un CANDIDATO VÁLIDO: una fase/polimorfo cristalino concreto, con patrón PXRD publicado o depositado, cuya estructura cristalina NO está resuelta.

Criterios estrictos:
- ALCANCE: solo cristales MOLECULARES ORGÁNICOS (fármacos/APIs, cocristales, sales y solvatos orgánicos, pigmentos y energéticos orgánicos, moléculas pequeñas). Rellena "tipo_material". Si es inorgánico (óxidos, aleaciones, zeolitas, perovskitas, minerales, cerámicas), un MOF/COF/polímero de coordinación, o una proteína/macromolécula, pon es_candidato=false.
- es_candidato=true SOLO si hay evidencia textual de que la estructura de ESA fase sigue sin resolver (sin_resolver) o hay una propuesta no confirmada (dudosa).
- Si el trabajo resuelve la estructura (por cristal único, 3D ED, Rietveld, CSP validada...), es "resuelta" y NO es candidato.
- Si solo menciona difracción sin hablar de una fase concreta sin resolver, NO es candidato.
- RESULTADO DEL TRABAJO: distingue la frase de contexto ("la estructura es desconocida") del resultado final del propio trabajo. Si el trabajo RESUELVE o determina la estructura de esa fase (3D ED, cristal único, Rietveld, CSP validada, "completion of the structural characterization"...), pon "resuelta_en_este_trabajo": true. Solo es candidato real si tras el trabajo la estructura sigue sin resolver ("resuelta_en_este_trabajo": false). Busca en el abstract y en los fragmentos la conclusión.
- Si la fuente es "google_patents": es candidato (estado "sin_resolver" o "dudosa") si describe una forma cristalina/polimorfo orgánico caracterizado por picos PXRD (2theta) sin reportar estructura de cristal único ni coordenadas atómicas; si solo es una patente de síntesis química sin PXRD ni polimorfos, es_candidato=false.
- "calidad_pxrd": indica si el patrón PXRD de la fase sin resolver es de fase "pura", solo aparece en "mezcla" con otras formas (ej. pocos picos extra), "sin_pxrd" si no hay patrón de esa fase, o "desconocido".
- "cita_literal" debe ser una frase COPIADA CARACTER A CARACTER del texto proporcionado (título, resumen o fragmentos). Si no hay ninguna, usa "". NO parafrasees ni traduzcas.
- NO inventes lambda, ficheros ni compuestos. Si no aparece, null.
- "ficheros_pxrd": solo nombres que estén en la lista de ficheros proporcionada.
- "confianza": 0.0 a 1.0.
- "cita_literal": MÁXIMO 300 caracteres, sin saltos de línea; si contiene comillas dobles, escápalas (\") o usa un fragmento sin comillas.
- "razon": máximo 200 caracteres.

Responde ÚNICAMENTE con un objeto JSON (sin markdown, sin texto extra):
{
  "es_candidato": true|false,
  "tipo_material": "molecular_organico"|"inorganico"|"mof_coordinacion"|"macromolecula"|"otro",
  "compuesto": string|null,
  "forma": string|null,
  "estado_estructura": "sin_resolver"|"resuelta"|"dudosa",
  "resuelta_en_este_trabajo": true|false,
  "cita_literal": string,
  "radiacion": string|null,
  "lambda_angstrom": number|null,
  "ficheros_pxrd": [string],
  "z_prima_propuesto": string|null,
  "calidad_pxrd": "pura"|"mezcla"|"sin_pxrd"|"desconocido",
  "confianza": number,
  "razon": string (breve, en español)
}"""


PATENT_SYSTEM_PROMPT = """Eres un cristalógrafo experto en difracción de polvo (PXRD) y predicción de estructuras (CSP).
Se te da el texto y fragmentos de una PATENTE farmacéutica/química (Google Patents).
En patentes de polimorfos casi nunca se dice explícitamente "la estructura está sin resolver": normalmente se caracteriza una forma cristalina nueva mediante picos PXRD (2theta) SIN resolver la estructura de cristal único ni dar coordenadas atómicas.

Criterios para patentes:
- ALCANCE: solo cristales MOLECULARES ORGÁNICOS.
- es_candidato=true y estado_estructura="sin_resolver" si la patente describe y caracteriza al menos una forma cristalina/polimorfo orgánico con picos PXRD (2theta) y NO reporta una estructura cristalina resuelta (coordenadas atómicas / CIF / single-crystal XRD resuelta de esa forma).
- es_candidato=false SOLO si: (a) es una patente de síntesis química sin formas cristalinas/PXRD, (b) es inorgánica/macromolécula, o (c) la patente resuelve explícitamente la estructura de cristal único (con parámetros de celda y coordenadas atómicas) de todas las formas.
- "cita_literal": copia una frase EXACTA (máximo 300 caracteres, sin saltos de línea) del texto proporcionado que describa la forma cristalina y sus picos PXRD.
- "razon": máximo 200 caracteres en español.

Responde ÚNICAMENTE con un objeto JSON válido (sin markdown, sin texto extra):
{
  "es_candidato": true|false,
  "tipo_material": "molecular_organico"|"inorganico"|"mof_coordinacion"|"macromolecula"|"otro",
  "compuesto": string|null,
  "forma": string|null,
  "estado_estructura": "sin_resolver"|"resuelta"|"dudosa",
  "resuelta_en_este_trabajo": false,
  "cita_literal": string,
  "radiacion": string|null,
  "lambda_angstrom": number|null,
  "ficheros_pxrd": [],
  "z_prima_propuesto": string|null,
  "calidad_pxrd": "pura"|"mezcla"|"sin_pxrd"|"desconocido",
  "confianza": number,
  "razon": string
}"""


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    # Elimina bloques <think>...</think> de modelos de razonamiento
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.S).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    # Busca objetos JSON balanceados y devuelve el ÚLTIMO que tenga 'es_candidato'
    # (el razonamiento previo puede contener llaves sueltas).
    best: dict[str, Any] | None = None
    depth, start, in_str, esc = 0, -1, False, False
    for i, ch in enumerate(cleaned):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"' and depth > 0:
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(cleaned[start : i + 1], strict=False)
                except json.JSONDecodeError:
                    # Reparación mínima: si el modelo dice es_candidato=false no necesitamos el resto.
                    frag = cleaned[start : i + 1]
                    m = re.search(r'"es_candidato"\s*:\s*(true|false)', frag)
                    if m and m.group(1) == "false":
                        best = {"es_candidato": False, "estado_estructura": "resuelta",
                                "razon": "(JSON malformado; descartado)"}
                    continue
                if isinstance(obj, dict) and "es_candidato" in obj:
                    best = obj
    if best is None:
        raise ValueError(f"La respuesta no contiene el JSON esperado: {text[:200]!r}...")
    return best


def _build_user_content(record: RawRecord) -> str:
    parts = [
        f"FUENTE: {record.source}",
        f"DOI: {record.doi or 'desconocido'}",
        f"FICHEROS DISPONIBLES: {json.dumps([f['name'] for f in record.files], ensure_ascii=False)}",
        f"TEXTO (título + resumen):\n{record.text[:5000]}",
    ]
    if record.snippets:
        parts.append(
            "FRAGMENTOS DEL TEXTO COMPLETO (posibles frases sobre estructura no resuelta):\n"
            + "\n---\n".join(record.snippets)
        )
    return "\n\n".join(parts)


def _call(payload: dict[str, Any], base_url: str, api_key: str, timeout: int, retries: int = 2) -> dict[str, Any]:
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"HTTP {exc.code} de NVIDIA NIM: {body}") from exc
    raise RuntimeError("unreachable")


def classify_record(
    record: RawRecord,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    api_key = api_key or os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise RuntimeError("Falta NVIDIA_API_KEY en el entorno.")
    model = model or os.environ.get("NVIDIA_MODEL", DEFAULT_MODEL)
    base_url = (base_url or os.environ.get("NVIDIA_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
    max_tokens = int(os.environ.get("NVIDIA_MAX_TOKENS", "4096"))

    sys_prompt = PATENT_SYSTEM_PROMPT if record.source == "google_patents" else SYSTEM_PROMPT
    last_err: Exception | None = None
    # Hasta 2 intentos: el segundo con más tokens (modelos de razonamiento).
    for attempt in range(2):
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "/no_think\n" + sys_prompt},
                {"role": "user", "content": _build_user_content(record)},
            ],
            "temperature": 0.0,
            "max_tokens": max_tokens * (2 if attempt else 1),
        }
        # Intenta desactivar el razonamiento; si el modelo no lo admite (HTTP 400), reintenta sin ello.
        if os.environ.get("NVIDIA_THINKING", "off") == "off":
            payload["chat_template_kwargs"] = {"enable_thinking": False}
            try:
                data = _call(payload, base_url, api_key, timeout)
            except RuntimeError as exc:
                if "HTTP 400" not in str(exc):
                    raise
                payload.pop("chat_template_kwargs")
                data = _call(payload, base_url, api_key, timeout)
        else:
            data = _call(payload, base_url, api_key, timeout)
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        if not content.strip():
            content = msg.get("reasoning_content") or msg.get("reasoning") or ""
        try:
            if not content.strip():
                raise ValueError(f"respuesta vacía (finish_reason={choice.get('finish_reason')})")
            result = _extract_json_object(content)
            result["_model"] = model
            return result
        except (ValueError, json.JSONDecodeError) as exc:
            last_err = exc
    raise RuntimeError(f"{model}: {last_err}. Prueba otro modelo con --model o sube NVIDIA_MAX_TOKENS.")
