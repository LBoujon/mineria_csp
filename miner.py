#!/usr/bin/env python3
"""Orquestador CLI de xrpd_miner.

Flujo: recolectar -> dedupe -> prefiltro (sin LLM) -> [texto completo EuropePMC]
       -> modelo rápido -> modelo intensivo (solo candidatos) -> verificar cita -> exportar.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collectors import (
    Budget,
    RawRecord,
    dedupe,
    fetch_datacite,
    fetch_europepmc,
    fetch_fulltext_europepmc,
    resolve_pmcid,
    fetch_openalex,
    fetch_openalex_journals,
    fetch_chemrxiv,
    fetch_citation_graph,
    fetch_patent,
    fetch_semanticscholar,
    cod_lookup,
    enrich_abstract_crossref,
    extract_pxrd_data_clues,
    extract_wavelength,
    fetch_zenodo,
    looks_organic,
    looks_relevant,
    DIFFRACTION_RE,
)
from nvidia_agent import DEFAULT_MODEL, DEFAULT_VERIFY_MODEL, classify_record
import os

# Consultas dirigidas a "estructura sin resolver" (sintaxis booleana, válida en las 3 fuentes).
PRESETS: dict[str, list[str]] = {
    "sin_resolver": [
        '"powder X-ray diffraction" AND ("structure remains unsolved" OR "structure could not be solved" OR "structure is unknown" OR "unable to solve the structure")',
        'polymorph AND ("crystal structure" AND (unsolved OR unknown)) AND (PXRD OR XRPD)',
    ],
    "indexado": [
        '(polymorph OR "crystalline form") AND ("could be indexed" OR "unit cell" ) AND ("not able to solve" OR "could not be solved" OR "structure solution")',
    ],
    # Control positivo: debe recuperar flavona III (Petrick/Braun 2024) y quercetina QA2.
    "control": [
        '"flavone" AND (cocrystals OR "form III") AND ("not able to solve" OR "could not be solved")',
        'quercetin AND anhydrous AND ("remains unsolved" OR "still unknown")',
    ],
    "datos_zenodo": [
        'PXRD polymorph "powder diffraction" data',
        'XRPD "crystal form" unsolved structure',
    ],
    "solid_form": [
        '"solid form landscape" AND (PXRD OR XRPD) AND ("unsolved" OR "not able to solve" OR "could not be solved" OR "remains unknown")',
        '"polymorph screening" AND (PXRD OR XRPD) AND ("unsolved" OR "could not be solved" OR "could be indexed")',
        '"crystal structure prediction" AND polymorph AND (PXRD OR XRPD) AND ("remains unsolved" OR "still unknown" OR "could not be solved")',
    ],
    "grupos_zenodo": [
        'Braun (PXRD OR XRPD OR polymorph)',
        'polymorph (PXRD OR XRPD OR "powder X-ray diffraction")',
        '"solid form" (PXRD OR XRPD OR "powder diffraction")',
        'cocrystal polymorph (PXRD OR XRPD)',
    ],
    "batida_oa": [
        '"solid form landscape" AND (PXRD OR XRPD) AND ("unsolved" OR "not able to solve" OR "could not be solved" OR "remains unknown")',
        '"polymorph screening" AND (PXRD OR XRPD) AND ("unsolved" OR "could not be solved" OR "could be indexed")',
        '("remains unsolved" OR "still unsolved") AND (polymorph OR solvate OR cocrystal) AND (PXRD OR XRPD OR "powder diffraction")',
        '("could not be solved" OR "not able to solve" OR "unable to solve") AND (polymorph OR "crystal form" OR "crystalline form") AND (PXRD OR XRPD)',
        '("crystal structure" AND ("remains unknown" OR "is still unknown" OR "has not been solved")) AND (polymorph OR cocrystal OR anhydrate) AND (PXRD OR XRPD)',
        '("could be indexed" OR "was indexed") AND ("not able to solve" OR "could not be solved") AND (polymorph OR cocrystal) AND (PXRD OR XRPD)',
        '("elusive polymorph" OR "concomitant polymorph" OR "metastable polymorph") AND ("unsolved" OR "could not be solved" OR "remains unknown") AND (PXRD OR XRPD)',
        '("variable temperature" OR "VT-PXRD" OR "VT-XRPD") AND (polymorph OR solvate) AND ("unsolved" OR "could not be solved" OR "remains unknown")',
    ],
    "intensiva_oa": [
        '"solid form landscape" AND (PXRD OR XRPD) AND ("unsolved" OR "not able to solve" OR "could not be solved" OR "remains unknown")',
        '"polymorph screening" AND (PXRD OR XRPD) AND ("unsolved" OR "could not be solved" OR "could be indexed")',
        '("remains unsolved" OR "still unsolved") AND (polymorph OR solvate OR cocrystal OR anhydrate) AND (PXRD OR XRPD OR "powder diffraction")',
        '("could not be solved" OR "not able to solve" OR "unable to solve") AND (polymorph OR "crystal form" OR "crystalline form") AND (PXRD OR XRPD)',
        '("crystal structure" AND ("remains unknown" OR "is still unknown" OR "has not been solved")) AND (polymorph OR cocrystal OR anhydrate) AND (PXRD OR XRPD)',
        '("could be indexed" OR "was indexed") AND ("not able to solve" OR "could not be solved" OR "unsolved") AND (polymorph OR cocrystal) AND (PXRD OR XRPD)',
        '("elusive polymorph" OR "concomitant polymorph" OR "metastable polymorph") AND ("unsolved" OR "could not be solved" OR "remains unknown") AND (PXRD OR XRPD)',
        '("variable temperature" OR "VT-PXRD" OR "VT-XRPD") AND (polymorph OR solvate) AND ("unsolved" OR "could not be solved" OR "remains unknown")',
        '("desolvation" OR "dehydration") AND ("anhydrous" OR "anhydrate") AND ("remains unsolved" OR "could not be solved" OR "structure is unknown") AND (PXRD OR XRPD)',
        '("melt crystallization" OR "cold crystallization" OR "quench cooling") AND polymorph AND ("unsolved" OR "could not be solved" OR "unknown structure") AND (PXRD OR XRPD)',
        '("pharmaceutical" OR "drug" OR "API") AND polymorph AND ("structure remains unsolved" OR "structure could not be solved" OR "crystal structure is unknown")',
        '("organic pigment" OR "organic semiconductor" OR "energetic" OR "cocrystal") AND ("remains unsolved" OR "could not be solved" OR "structure is unknown") AND (PXRD OR XRPD)',
    ],
    "ampliada_oa": [
        '("no single crystal" OR "single crystals could not be obtained" OR "single crystals could not be grown" OR "unsuitable for single-crystal") AND (polymorph OR cocrystal OR anhydrate) AND (PXRD OR XRPD)',
        '("Pawley refinement" OR "Le Bail") AND (polymorph OR "crystalline form") AND ("not solved" OR "unsolved" OR "no structure" OR "without a crystal structure") AND (PXRD OR XRPD)',
        '("metastable form" OR "kinetic polymorph" OR "transient polymorph" OR "high-temperature polymorph") AND (PXRD OR XRPD) AND ("unknown" OR "unsolved" OR "not determined" OR "not elucidated")',
        '("amorphous" OR "glass" OR "melt" OR "milling") AND ("new polymorph" OR "novel polymorph" OR "new crystalline form") AND (PXRD OR XRPD) AND ("unknown" OR "unsolved" OR "not solved" OR "not determined")',
        '("solid-state NMR" OR "ssNMR") AND (PXRD OR XRPD) AND polymorph AND ("unsolved" OR "unknown structure" OR "not solved" OR "could not be determined")',
        '"crystal structure prediction" AND ("experimental polymorph" OR "observed polymorph" OR "known polymorph") AND ("unsolved" OR "unknown" OR "not solved" OR "not yet determined") AND (PXRD OR XRPD)',
        '(cocrystal OR "co-crystal" OR "molecular salt") AND ("structure remains" OR "structure is still" OR "could not be determined" OR "not elucidated") AND (PXRD OR XRPD)',
        '(dehydration OR desolvation) AND (anhydrate OR "anhydrous form") AND (PXRD OR XRPD) AND ("unsolved" OR "not determined" OR "unknown structure" OR "no single crystal")',
    ],
    "revistas_top": [
        "polymorph PXRD unsolved structure",
        "polymorph XRPD unknown crystal structure",
        "solid form landscape PXRD unsolved",
        "cocrystal polymorph PXRD indexed not solved",
        "anhydrate desolvation PXRD unknown structure",
    ],
    "solvatos_cocristales": [
        '("VT-XRPD" OR "VT-PXRD" OR "variable-temperature") AND (solvate OR cocrystal OR polymorph) AND ("indexed" OR "Pawley") AND ("unsolved" OR "not solved" OR "no satisfactory solution")',
        '(cocrystal OR "co-crystal" OR solvate) AND ("unit cell" OR "indexed") AND ("could not be solved" OR "remains unsolved" OR "unable to solve" OR "not solved") AND (PXRD OR XRPD)',
        '(polymorph OR "crystalline form") AND ("DASH" OR "TOPAS" OR "FOX" OR "EXPO" OR "DICVOL" OR "N-TREOR") AND ("unsolved" OR "could not be solved" OR "no satisfactory solution") AND (PXRD OR XRPD)',
        '("polymorph" OR "cocrystal" OR "anhydrate") AND ("crystal structure" AND ("remains unsolved" OR "could not be solved")) AND ("10.5281/zenodo" OR "KnowledgeBase" OR "figshare" OR "supporting information")',
    ],
    "chemrxiv": [
        "polymorph crystal structure PXRD",
        "polymorph XRPD unsolved unknown",
        "crystal structure prediction polymorph PXRD",
        "cocrystal solvate PXRD polymorph",
    ],
    "iucr_oa": [
        '(ISSN:2052-5206 OR ISSN:2052-2525 OR ISSN:1600-5767 OR ISSN:2053-2296) AND (polymorph OR solvate OR cocrystal) AND ("unsolved" OR "could not be solved" OR "remains unknown" OR "no satisfactory solution") AND (PXRD OR XRPD OR "powder diffraction")',
        '(ISSN:2052-5206 OR ISSN:2052-2525 OR ISSN:1600-5767) AND ("VT-XRPD" OR "VT-PXRD" OR "Pawley" OR "DASH" OR "TOPAS") AND (polymorph OR solvate) AND ("indexed" OR "unsolved" OR "not solved")',
    ],
    "grupos_top_oa": [
        '(AUTH:"Braun DE" OR AUTH:"Griesser" OR AUTH:"Oswald IDH" OR AUTH:"Florence AJ") AND (polymorph OR solvate OR cocrystal OR anhydrate) AND (PXRD OR XRPD) AND ("unsolved" OR "not able to solve" OR "could not be solved" OR "remains unknown")',
        '(AUTH:"Price SL" OR AUTH:"Day GM" OR AUTH:"Cruz-Cabeza" OR AUTH:"Neumann MA" OR AUTH:"van de Streek") AND (polymorph OR solvate OR cocrystal) AND (PXRD OR XRPD) AND ("unsolved" OR "unknown" OR "could not be solved" OR "not yet determined")',
        '(AUTH:"Yu L" OR AUTH:"Matzger" OR AUTH:"Nangia" OR AUTH:"Desiraju" OR AUTH:"Boldyreva" OR AUTH:"Braga D" OR AUTH:"Grepioni") AND (polymorph OR solvate OR cocrystal) AND (PXRD OR XRPD) AND ("unsolved" OR "could not be solved" OR "remains unknown" OR "no single crystal")',
        '(AUTH:"Zaworotko" OR AUTH:"Friscic" OR AUTH:"Lusi M" OR AUTH:"Reddy CM" OR AUTH:"Emmerling" OR AUTH:"Harris KD" OR AUTH:"Shankland") AND (polymorph OR solvate OR cocrystal) AND (PXRD OR XRPD) AND ("unsolved" OR "could not be solved" OR "remains unknown" OR "no single crystal")',
    ],
}


def normalize_ws(text: str) -> str:
    s = (text or "").lower()
    s = s.replace("2θ", "2theta").replace("2 θ", "2theta").replace("θ", "theta")
    s = s.replace("°", "").replace("±", "+/-")
    return re.sub(r"\s+", " ", s).strip()


def verify_quote(quote: str | None, source_text: str) -> str:
    if not quote or not quote.strip():
        return "sin_cita"
    return "comprobado" if normalize_ws(quote) in normalize_ws(source_text) else "no comprobado"


def slugify_id(record_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", record_id).strip("_")


def download_file(url: str, dest: Path, timeout: int = 60) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "xrpd_miner/0.2 (academic research)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        dest.write_bytes(resp.read())


def export_candidate(
    out_dir: Path,
    record: RawRecord,
    analysis: dict[str, Any],
    fast: dict[str, Any] | None,
    do_download: bool,
    budget: Budget | None = None,
) -> tuple[Path, str]:
    estado_cita = verify_quote(analysis.get("cita_literal"), record.verification_text())

    # Resuelta en el propio trabajo => banco de casos de validación (estructura conocida + PXRD).
    # Sin cita comprobada => a revisión manual.
    if analysis.get("resuelta_en_este_trabajo") is True:
        base = out_dir / "_resueltos_en_el_trabajo"
    elif estado_cita == "comprobado":
        base = out_dir
    else:
        base = out_dir / "_revisar"
    cand_dir = base / slugify_id(record.record_id)
    cand_dir.mkdir(parents=True, exist_ok=True)

    valid_names = {f["name"] for f in record.files}
    wanted = [n for n in (analysis.get("ficheros_pxrd") or []) if n in valid_names]

    downloaded: list[str] = []
    if do_download and record.files:
        for f in record.files:
            if wanted and f["name"] not in wanted:
                continue
            if not f.get("url"):
                continue
            dest = cand_dir / Path(f["name"]).name
            try:
                download_file(f["url"], dest)
                downloaded.append(dest.name)
            except Exception as exc:
                print(f"  [aviso] No se pudo descargar {f['name']}: {exc}")

    cod = None
    if budget is not None and analysis.get("compuesto"):
        try:
            cod = cod_lookup(str(analysis["compuesto"]), budget)
        except RuntimeError:
            cod = {"consultado": False, "error": "presupuesto agotado"}

    lam = analysis.get("lambda_angstrom")
    rad = analysis.get("radiacion")
    lam_src = "llm" if lam is not None else None
    if lam is None or rad is None:
        rx_lam, rx_rad = extract_wavelength(record.verification_text())
        if lam is None and rx_lam is not None:
            lam = rx_lam
            lam_src = "regex"
        if rad is None and rx_rad is not None:
            rad = rx_rad

    pistas_pxrd = extract_pxrd_data_clues(record.verification_text())

    metadata = {
        "id": record.record_id,
        "fuente": record.source,
        "url": record.url,
        "doi": record.doi,
        "titulo": record.title,
        "compuesto": analysis.get("compuesto"),
        "forma": analysis.get("forma"),
        "estado_estructura": analysis.get("estado_estructura"),
        "resuelta_en_este_trabajo": analysis.get("resuelta_en_este_trabajo"),
        "tipo_material": analysis.get("tipo_material"),
        "z_prima_propuesto": analysis.get("z_prima_propuesto"),
        "calidad_pxrd": analysis.get("calidad_pxrd"),
        "cita_literal": analysis.get("cita_literal"),
        "estado_cita": estado_cita,
        "texto_completo_usado": bool(record.fulltext),
        "radiacion": rad,
        "lambda": lam,
        "lambda_origen": lam_src,
        "confianza": analysis.get("confianza"),
        "razon": analysis.get("razon"),
        "ficheros_disponibles": sorted(valid_names),
        "ficheros_pxrd_sugeridos": wanted,
        "ficheros_descargados": downloaded,
        "pistas_datos_pxrd": pistas_pxrd,
        "csd_comprobada": False,
        "cod_cruce": cod,
        "modelo_rapido": (fast or {}).get("_model"),
        "modelo_intensivo": analysis.get("_model") if fast is not None and analysis is not fast else None,
        "fecha_extraccion": datetime.now(timezone.utc).isoformat(),
    }
    (cand_dir / "metadatos.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return cand_dir, estado_cita


def main() -> int:
    p = argparse.ArgumentParser(description="Minero de candidatos PXRD sin resolver con NVIDIA NIM.")
    g = p.add_mutually_exclusive_group(required=False)
    g.add_argument("--query", help="Consulta libre (sintaxis booleana con comillas, AND, OR).")
    g.add_argument("--preset", choices=sorted(PRESETS), help="Conjunto de consultas dirigidas.")
    p.add_argument("--seed-doi", action="append", default=[],
                   help="DOI de un artículo semilla (repetible): recolecta quienes lo citan y sus referencias (OpenAlex).")
    p.add_argument("--seeds-file", type=Path, help="Fichero con un DOI por línea (semillas).")
    p.add_argument("--patent", action="append", default=[],
                   help="ID o URL de Google Patents (repetible, ej. EP2292609A1).")
    p.add_argument("--patents-file", type=Path, help="Fichero con un ID/URL de patente por línea.")
    p.add_argument("--no-crossref", action="store_true", help="No completar abstracts faltantes vía Crossref.")
    p.add_argument("--skip-existing", action="store_true", help="Saltar registros ya guardados en entrada/.")
    p.add_argument("--source", choices=("zenodo", "europepmc", "openalex", "openalex_top", "chemrxiv", "datacite", "semanticscholar", "all"), default="all")
    p.add_argument("--limit", type=int, default=5, help="Registros por fuente y consulta.")
    p.add_argument("--budget", type=int, default=40, help="Máx. peticiones HTTP externas (no cuenta el LLM).")
    p.add_argument("--max-llm", type=int, default=30, help="Máx. registros a enviar al LLM rápido.")
    p.add_argument("--model", default=None, help=f"Modelo rápido (env NVIDIA_MODEL o {DEFAULT_MODEL}).")
    p.add_argument(
        "--verify-model",
        default=None,
        help=f"Modelo intensivo para candidatos (env NVIDIA_VERIFY_MODEL o {DEFAULT_VERIFY_MODEL}).",
    )
    p.add_argument("--no-verify", action="store_true", help="No usar el modelo intensivo.")
    p.add_argument("--no-fulltext", action="store_true", help="No descargar texto completo de Europe PMC.")
    p.add_argument("--any-access", action="store_true", help="Europe PMC: incluir no open access.")
    p.add_argument("--include-inorganic", action="store_true", help="No filtrar a cristales moleculares orgánicos.")
    p.add_argument("--no-prefilter", action="store_true", help="Desactivar prefiltro de difracción.")
    p.add_argument("--out", type=Path, default=Path("entrada"))
    p.add_argument("--download", action="store_true", help="Descargar ficheros PXRD (Zenodo) de candidatos.")
    p.add_argument("--dry-run", action="store_true", help="Solo recolectar; sin LLM.")
    args = p.parse_args()
    seeds = list(args.seed_doi)
    if args.seeds_file:
        for line in args.seeds_file.read_text(encoding="utf-8").splitlines():
            clean = line.split("#", 1)[0].strip()
            if clean:
                seeds.append(clean)
    patents = list(args.patent)
    if args.patents_file:
        for line in args.patents_file.read_text(encoding="utf-8").splitlines():
            clean = line.split("#", 1)[0].strip()
            if clean:
                patents.append(clean)
    if not (args.query or args.preset or seeds or patents):
        p.error("indica --query, --preset, --seed-doi/--seeds-file o --patent/--patents-file")

    budget = Budget(max_requests=args.budget)
    queries = [args.query] if args.query else (PRESETS[args.preset] if args.preset else [])
    sources = ("zenodo", "europepmc", "openalex", "datacite", "semanticscholar") if args.source == "all" else (args.source,)

    records: list[RawRecord] = []
    for q in queries:
        for src in sources:
            print(f"[recolector] {src}: {q[:90]}")
            try:
                if src == "zenodo":
                    found = fetch_zenodo(q, args.limit, budget)
                elif src == "europepmc":
                    found = fetch_europepmc(q, args.limit, budget, open_access=not args.any_access)
                elif src == "semanticscholar":
                    found = fetch_semanticscholar(q, args.limit, budget)
                elif src == "datacite":
                    found = fetch_datacite(q, args.limit, budget)
                elif src == "openalex_top":
                    found = fetch_openalex_journals(q, args.limit, budget)
                elif src == "chemrxiv":
                    found = fetch_chemrxiv(q, args.limit, budget)
                else:
                    found = fetch_openalex(q, args.limit, budget)
            except RuntimeError as exc:  # presupuesto agotado
                print(f"  [stop] {exc}")
                break
            except Exception as exc:
                print(f"  [aviso] fallo en {src}: {exc}")
                continue
            print(f"  -> {len(found)} registros (peticiones: {budget.used}/{budget.max_requests})")
            records.extend(found)

    for doi in seeds:
        print(f"[citation graph] semilla {doi}")
        try:
            found = fetch_citation_graph(doi, args.limit, budget)
        except RuntimeError as exc:
            print(f"  [stop] {exc}")
            break
        except Exception as exc:
            print(f"  [aviso] semilla {doi}: {exc}")
            continue
        print(f"  -> {len(found)} artículos (citantes + referencias; peticiones: {budget.used}/{budget.max_requests})")
        records.extend(found)

    for pat in patents:
        print(f"[patente] Google Patents: {pat}")
        try:
            rec = fetch_patent(pat, budget)
        except RuntimeError as exc:
            print(f"  [stop] {exc}")
            break
        except Exception as exc:
            print(f"  [aviso] patente {pat}: {exc}")
            continue
        print(f"  -> {rec.record_id}: {rec.title[:70]} (snippets={len(rec.snippets)}; peticiones: {budget.used}/{budget.max_requests})")
        records.append(rec)

    records = dedupe(records)
    print(f"\n[dedupe] {len(records)} registros únicos", flush=True)

    vistos_path = args.out / "_vistos.txt"
    existing_ids: set[str] = set()
    if args.skip_existing and args.out.exists():
        for sub in (args.out, args.out / "_revisar", args.out / "_resueltos_en_el_trabajo"):
            if sub.exists():
                existing_ids.update(d.name for d in sub.iterdir() if d.is_dir())
        if vistos_path.exists():
            existing_ids.update(
                l.strip() for l in vistos_path.read_text(encoding="utf-8").splitlines() if l.strip()
            )
        before = len(records)
        records = [r for r in records if slugify_id(r.record_id) not in existing_ids]
        print(f"[skip-existing] {len(records)}/{before} nuevos (ya vistos: {before - len(records)})", flush=True)

    if not args.include_inorganic:
        before = len(records)
        records = [r for r in records if looks_organic(r)]
        print(f"[filtro orgánico] {len(records)}/{before} tras excluir inorgánicos evidentes", flush=True)

    # Limitar antes de Crossref y texto completo para no descargar cientos de XMLs innecesarios
    work_records = records[: args.max_llm + 20] if not args.dry_run else records

    if not args.no_crossref:
        enriched = 0
        for r in work_records:
            try:
                if enrich_abstract_crossref(r, budget):
                    enriched += 1
            except RuntimeError as exc:
                print(f"  [stop crossref] {exc}", flush=True)
                break
        if enriched:
            print(f"[crossref/epmc] {enriched} abstracts completados", flush=True)

    if not args.no_prefilter:
        before = len(work_records)
        work_records = [r for r in work_records if looks_relevant(r)]
        print(f"[prefiltro] {len(work_records)}/{before} relevantes (difracción/orgánico)", flush=True)

    # Texto completo para Europe PMC (aporta las frases clave "structure unsolved").
    if not args.no_fulltext:
        for i, r in enumerate(work_records, 1):
            try:
                resolve_pmcid(r, budget)  # OpenAlex/otros: PMCID por DOI
                if r.pmcid:
                    fetch_fulltext_europepmc(r, budget)
            except RuntimeError as exc:
                print(f"  [stop texto completo] {exc}", flush=True)
                break
            if r.pmcid and r.fulltext:
                print(f"[texto completo {i}/{len(work_records)}] {r.record_id}: {len(r.snippets)} fragmentos relevantes", flush=True)

    records = work_records

    if args.dry_run:
        for r in records:
            print(f"- {r.record_id} | {r.doi or 'sin DOI'} | {r.title[:80]} | files={len(r.files)} | snippets={len(r.snippets)}")
        return 0

    fast_model = args.model or os.environ.get("NVIDIA_MODEL", DEFAULT_MODEL)
    strong_model = args.verify_model or os.environ.get("NVIDIA_VERIFY_MODEL", DEFAULT_VERIFY_MODEL)
    print(f"\n[modelos] rápido={fast_model} | intensivo={'(desactivado)' if args.no_verify else strong_model}")

    def mark_seen(rec_id: str) -> None:
        slug = slugify_id(rec_id)
        if slug in existing_ids:
            return
        existing_ids.add(slug)
        args.out.mkdir(parents=True, exist_ok=True)
        with vistos_path.open("a", encoding="utf-8") as fh:
            fh.write(slug + "\n")

    exported = review = solved_here = skipped = 0
    evaluated = 0
    for r in records:
        if evaluated >= args.max_llm:
            break
        if args.skip_existing and slugify_id(r.record_id) in existing_ids:
            skipped += 1
            print(f"[ya visto] {r.record_id}")
            continue
        # Puerta anti-ruido: sin fragmentos de 'no resuelta' y sin difracción en el resumen, no gastar LLM.
        if not r.snippets and not DIFFRACTION_RE.search(r.text):
            skipped += 1
            print(f"[omitido] {r.record_id}: sin difracción ni frases de 'no resuelta' ({r.title[:60]})")
            continue
        evaluated += 1
        print(f"[rápido {evaluated}/{args.max_llm}] {r.record_id}: {r.title[:70]}")
        try:
            fast = classify_record(r, model=fast_model)
        except Exception as exc:
            print(f"  [error] {exc}")
            continue
        mark_seen(r.record_id)
        if not fast.get("es_candidato"):
            print(f"  -> descartado ({fast.get('estado_estructura')}): {str(fast.get('razon'))[:100]}")
            continue
        if not args.include_inorganic and fast.get("tipo_material") not in (None, "molecular_organico"):
            print(f"  -> descartado (tipo_material={fast.get('tipo_material')})")
            continue

        final = fast
        if not args.no_verify:
            print(f"  [intensivo] revisando con {strong_model}...")
            try:
                final = classify_record(r, model=strong_model)
            except Exception as exc:
                print(f"  [aviso] fallo del intensivo, se conserva el resultado rápido: {exc}")
                final = fast
            if not final.get("es_candidato"):
                print(f"  -> rechazado por el intensivo: {str(final.get('razon'))[:100]}")
                continue
            if not args.include_inorganic and final.get("tipo_material") not in (None, "molecular_organico"):
                print(f"  -> rechazado por el intensivo (tipo_material={final.get('tipo_material')})")
                continue

        cand_dir, estado_cita = export_candidate(args.out, r, final, fast, args.download, budget)
        if final.get("resuelta_en_este_trabajo") is True:
            solved_here += 1
        elif estado_cita == "comprobado":
            exported += 1
        else:
            review += 1
        print(f"  -> CANDIDATO en {cand_dir} (estado={final.get('estado_estructura')}, cita={estado_cita}, conf={final.get('confianza')})")

    print(f"\nListo. Candidatos con cita comprobada: {exported} | a revisar (_revisar/): {review} | resueltos en el propio trabajo (_resueltos_en_el_trabajo/): {solved_here} | omitidos/vistos sin LLM: {skipped} | evaluados: {evaluated}")
    print(f"Peticiones HTTP externas: {budget.used}/{budget.max_requests}")
    try:
        import informe
        print(f"Informe: {informe.main(args.out)}")
    except Exception as exc:
        print(f"[aviso] no se pudo generar el informe: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
