#!/usr/bin/env python3
"""Genera entrada/INFORME.md: candidatos ordenados por puntuaci\u00f3n (sin LLM, sin red)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from collectors import UNSOLVED_RE


def zprime_value(z: object) -> float | None:
    m = re.search(r"\d+(\.\d+)?", str(z or ""))
    return float(m.group()) if m else None


ALREADY_REPORTED_RE = re.compile(
    r"(have been reported|has been reported|were reported|was reported|previously reported|reported by|already solved|already known)",
    re.I,
)


def score(m: dict) -> tuple[int, list[str]]:
    notas: list[str] = []
    s = 0
    cita = m.get("cita_literal") or ""
    if not UNSOLVED_RE.search(cita):
        s -= 15
        notas.append("la cita no afirma expl\u00edcitamente 'sin resolver'")
    if ALREADY_REPORTED_RE.search(cita):
        s -= 25
        notas.append("la cita sugiere que ya fue reportada/resuelta")
    conf = m.get("confianza")
    s += int(40 * float(conf)) if isinstance(conf, (int, float)) else 0
    if m.get("estado_cita") == "comprobado":
        s += 20
    else:
        notas.append("cita sin comprobar")
    if m.get("ficheros_disponibles"):
        s += 20
        notas.append("PXRD depositado")
    pistas = m.get("pistas_datos_pxrd") or {}
    if pistas.get("repositorios"):
        s += 5
        notas.append("repo: " + ", ".join(pistas["repositorios"][:2]))
    if pistas.get("pxrd_en_si"):
        s += 5
        notas.append("PXRD en SI")
    elif pistas.get("pxrd_en_figura"):
        s += 2
        notas.append("PXRD en Fig.")
    cod = m.get("cod_cruce") or {}
    if cod.get("consultado") and cod.get("n_coincidencias") == 0:
        s += 10
    elif cod.get("n_coincidencias"):
        notas.append(f"COD: {cod['n_coincidencias']} coincidencias (revisar si ya est\u00e1 resuelta)")
    zp = zprime_value(m.get("z_prima_propuesto"))
    if zp is None:
        s += 5
    elif zp <= 2:
        s += 10
    else:
        notas.append(f"Z'={zp:g} (CSP costosa)")
    if m.get("lambda") is None:
        notas.append("lambda sin determinar")
    else:
        s += 3
    if m.get("estado_estructura") == "dudosa":
        s -= 10
    cal = m.get("calidad_pxrd")
    if cal == "pura":
        s += 5
    elif cal == "mezcla":
        s -= 15
        notas.append("PXRD solo en mezcla")
    elif cal == "sin_pxrd":
        s -= 20
        notas.append("sin PXRD de la fase")
    return s, notas


def main(root: Path) -> Path:
    cands = []
    for f in sorted(root.glob("*/metadatos.json")):
        m = json.loads(f.read_text(encoding="utf-8"))
        s, notas = score(m)
        cands.append((s, m, notas, f.parent.name))
    cands.sort(key=lambda t: -t[0])

    # Agrupar/deduplicar por DOI conservando el de mayor puntuación
    deduped = []
    seen_dois: set[str] = set()
    dups = 0
    for item in cands:
        doi = (item[1].get("doi") or "").strip().lower()
        if doi and doi in seen_dois:
            dups += 1
            continue
        if doi:
            seen_dois.add(doi)
        deduped.append(item)
    cands = deduped

    lines = [
        "# Informe de candidatos (cristales moleculares org\u00e1nicos sin estructura resuelta)",
        "",
        "Puntuaci\u00f3n 0-100: confianza (40) + cita comprobada (20) + PXRD depositado (20) + repo/SI/Fig (2-5) + lambda (3) + COD=0 (10) + Z' \u2264 2 (10). Penaliza citas sin 'sin resolver' (-15) o que indican ya reportada/resuelta (-25).",
        f"Duplicados por DOI ocultos: {dups}.",
        "`csd_comprobada` es siempre false: cruzar con la CSD antes de calcular.",
        "",
        "| # | Pts | Compuesto / forma | Fuente | DOI | Z' | Notas |",
        "|---|-----|-------------------|--------|-----|----|-------|",
    ]
    for i, (s, m, notas, name) in enumerate(cands, 1):
        comp = f"{m.get('compuesto') or '?'} / {m.get('forma') or '?'}"
        doi = m.get("doi") or ""
        doi_l = f"[{doi}](https://doi.org/{doi})" if doi else "-"
        lines.append(
            f"| {i} | {s} | {comp} | {m.get('fuente')} ([{name}]({name}/metadatos.json)) | {doi_l} | "
            f"{m.get('z_prima_propuesto') or '-'} | {'; '.join(notas) or '-'} |"
        )
    lines += ["", "## Citas", ""]
    for s, m, _n, name in cands:
        lines.append(f"- **{m.get('compuesto')} {m.get('forma') or ''}** ({m.get('estado_cita')}): \u00ab{m.get('cita_literal')}\u00bb")
    if not cands:
        lines.append("_Sin candidatos._")

    out = root / "INFORME.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("entrada")
    print(main(root))
