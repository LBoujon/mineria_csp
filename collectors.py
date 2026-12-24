"""Recolectores deterministas (sin LLM) para Zenodo, Europe PMC y OpenAlex."""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

PXRD_EXTENSIONS = (".xy", ".xye", ".asc", ".dat", ".raw", ".brml", ".csv", ".txt", ".cif")

# Prefiltro determinista: debe hablar de difracción.
DIFFRACTION_RE = re.compile(
    r"x-?ray|xrpd|pxrd|powder diffraction|synchrotron|diffractogram|diffraction", re.I
)
# Frases que indican estructura no resuelta (se usan para extraer fragmentos del texto completo).
UNSOLVED_RE = re.compile(
    r"(unsolved|not (yet )?(been )?solved|could not (be )?solve|unable to solve|not able to solve|"
    r"remains? unknown|still unknown|structure (is|was|remains) unknown|unknown (crystal )?structure|"
    r"no (crystal )?structure (is|has been|was) (available|reported|determined)|"
    r"could not be (indexed|determined|elucidated)|not (yet )?(been )?(determined|elucidated|reported)|"
    r"structure determination (was|is) (not|unsuccessful|failed)|"
    r"single crystals? could not be (grown|obtained)|unsuitable for single[- ]crystal|"
    r"without a (known )?crystal structure)",
    re.I,
)


@dataclass
class Budget:
    max_requests: int
    used: int = 0

    def consume(self, n: int = 1) -> None:
        if self.used + n > self.max_requests:
            raise RuntimeError(
                f"Presupuesto de peticiones agotado ({self.used}/{self.max_requests})."
            )
        self.used += n


@dataclass
class RawRecord:
    record_id: str
    source: str
    title: str
    text: str  # título + resumen (limpio de HTML)
    doi: str | None = None
    url: str | None = None
    files: list[dict[str, Any]] = field(default_factory=list)
    pmcid: str | None = None
    fulltext: str = ""  # texto completo (si se obtuvo)
    snippets: list[str] = field(default_factory=list)

    def verification_text(self) -> str:
        """Texto contra el que se verifican las citas literales."""
        return f"{self.text}\n{self.fulltext}"


def strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


# Señales de material inorgánico / no molecular (se excluyen salvo que haya señales orgánicas).
INORGANIC_RE = re.compile(
    r"zeolite|alloy|intermetallic|perovskite|oxide|sulfide|selenide|telluride|nitride|boride|"
    r"ceramic|mineral|metal-organic framework|\bMOFs?\b|\bCOFs?\b|high[- ]pressure phases|"
    r"ferroelectric|superconduct|thermoelectric|semiconductor|battery|cathode|\bglass(es)?\b|"
    r"compositional space|Mg[–-]Fe|steel|corrosion|cement|clay",
    re.I,
)
ORGANIC_RE = re.compile(
    r"pharmaceutical|drug|\bAPI\b|co-?crystal|organic (molecule|compound|crystal)|molecular crystal|"
    r"polymorph|solvate|hydrate|flavon|quercetin|indomethacin|active pharmaceutical|"
    r"small[- ]molecule|amide|carboxylic|salt of|pigment|energetic",
    re.I,
)
# Aviso: "polymorph" también aparece en inorgánicos; el LLM hace el filtrado fino (tipo_material).


def looks_organic(record: RawRecord) -> bool:
    """Prefiltro determinista barato: descarta lo claramente inorgánico."""
    text = record.text
    if INORGANIC_RE.search(text) and not re.search(
        r"pharmaceutical|drug|\bAPI\b|co-?crystal|molecular crystal|organic (molecule|compound|crystal)|small[- ]molecule",
        text,
        re.I,
    ):
        return False
    return True


def looks_relevant(record: RawRecord) -> bool:
    # Europe PMC busca también en el texto completo: el resumen puede no mencionar difracción.
    if record.source == "europepmc":
        return True
    if record.source == "google_patents":
        return bool(DIFFRACTION_RE.search(record.text + " " + " ".join(record.snippets)))
    hay = record.text + " " + " ".join(f["name"] for f in record.files)
    return bool(DIFFRACTION_RE.search(hay) or ORGANIC_RE.search(hay))


def _get(url: str, budget: Budget, timeout: int = 30, retries: int = 2) -> bytes:
    for attempt in range(retries + 1):
        budget.consume(1)
        req = urllib.request.Request(
            url, headers={"User-Agent": "xrpd_miner/0.2 (academic research)"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def _get_json(url: str, budget: Budget) -> dict[str, Any]:
    return json.loads(_get(url, budget).decode("utf-8"))


def _reconstruct_openalex_abstract(inv_index: dict[str, list[int]] | None) -> str:
    if not inv_index:
        return ""
    max_pos = max(pos for positions in inv_index.values() for pos in positions)
    words = [""] * (max_pos + 1)
    for word, positions in inv_index.items():
        for pos in positions:
            words[pos] = word
    return " ".join(words).strip()


def fetch_zenodo(query: str, limit: int, budget: Budget) -> list[RawRecord]:
    params = urllib.parse.urlencode({"q": query, "size": limit, "sort": "bestmatch"})
    data = _get_json(f"https://zenodo.org/api/records?{params}", budget)
    records: list[RawRecord] = []
    for hit in data.get("hits", {}).get("hits", []):
        meta = hit.get("metadata", {})
        title = strip_html(meta.get("title", ""))
        desc = strip_html(meta.get("description", ""))
        files = []
        for f in hit.get("files", []) or []:
            key = f.get("key", "")
            if key.lower().endswith(PXRD_EXTENSIONS):
                files.append(
                    {"name": key, "size": f.get("size"), "url": f.get("links", {}).get("self")}
                )
        records.append(
            RawRecord(
                record_id=f"zenodo_{hit.get('id')}",
                source="zenodo",
                title=title,
                text=f"{title}\n\n{desc}".strip(),
                doi=meta.get("doi"),
                url=hit.get("links", {}).get("html"),
                files=files,
            )
        )
    return records


def fetch_europepmc(query: str, limit: int, budget: Budget, open_access: bool = True) -> list[RawRecord]:
    q = f"({query}) AND OPEN_ACCESS:y" if open_access else query
    params = urllib.parse.urlencode({"query": q, "format": "json", "pageSize": limit})
    data = _get_json(f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{params}", budget)
    records: list[RawRecord] = []
    for item in data.get("resultList", {}).get("result", []):
        pmcid = item.get("pmcid")
        title = strip_html(item.get("title", ""))
        abstract = strip_html(item.get("abstractText", ""))
        doi = item.get("doi")
        records.append(
            RawRecord(
                record_id=f"europepmc_{pmcid or item.get('id', 'unknown')}",
                source="europepmc",
                title=title,
                text=f"{title}\n\n{abstract}".strip(),
                doi=doi,
                url=f"https://europepmc.org/article/PMC/{pmcid}" if pmcid else (f"https://doi.org/{doi}" if doi else None),
                pmcid=pmcid,
            )
        )
    return records


GRAPH_SEARCH = "powder X-ray diffraction polymorph crystal structure unsolved indexing"


def _openalex_work_to_record(work: dict[str, Any]) -> RawRecord:
    raw_id = (work.get("id") or "").rsplit("/", 1)[-1] or "unknown"
    title = strip_html(work.get("title", "") or "")
    abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
    doi_url = work.get("doi")
    return RawRecord(
        record_id=f"openalex_{raw_id}",
        source="openalex",
        title=title,
        text=f"{title}\n\n{abstract}".strip(),
        doi=doi_url.replace("https://doi.org/", "") if doi_url else None,
        url=doi_url or work.get("id"),
    )


def fetch_citation_graph(seed_doi: str, limit: int, budget: Budget) -> list[RawRecord]:
    """Art\u00edculos que citan a la semilla y art\u00edculos que la semilla cita (OpenAlex)."""
    doi = seed_doi.strip().replace("https://doi.org/", "")
    seed = _get_json(f"https://api.openalex.org/works/https://doi.org/{urllib.parse.quote(doi, safe='/')}", budget)
    seed_id = (seed.get("id") or "").rsplit("/", 1)[-1]
    if not seed_id:
        return []
    out: list[RawRecord] = []
    # 1) citantes: ordenados por fecha (recientes primero; evita revisiones antiguas muy citadas)
    q = urllib.parse.urlencode(
        {"filter": f"cites:{seed_id}", "per-page": limit, "sort": "publication_date:desc"}
    )
    for w in _get_json(f"https://api.openalex.org/works?{q}", budget).get("results", []):
        out.append(_openalex_work_to_record(w))
    # 2) referencias de la semilla (una sola petici\u00f3n con OR de ids)
    refs = [r.rsplit("/", 1)[-1] for r in (seed.get("referenced_works") or [])][:limit]
    if refs:
        q = urllib.parse.urlencode({"filter": "openalex:" + "|".join(refs), "per-page": limit})
        for w in _get_json(f"https://api.openalex.org/works?{q}", budget).get("results", []):
            out.append(_openalex_work_to_record(w))
    return out


# CGD, CrystEngComm, Acta Cryst B, IUCrJ, Mol. Pharm., OPRD, Int. J. Pharm., J. Pharm. Sci., J. Appl. Cryst.
CRYST_ISSNS = "1528-7483|1466-8033|2052-5206|2052-2525|1543-8384|1083-6160|0378-5173|0022-3549|1600-5767"
CHEMRXIV_SOURCE_ID = "S4393918830"


def fetch_chemrxiv(query: str, limit: int, budget: Budget) -> list[RawRecord]:
    """Preprints de ChemRxiv vía OpenAlex (sin bloqueos Cloudflare)."""
    params = urllib.parse.urlencode(
        {
            "search": query,
            "filter": f"locations.source.id:{CHEMRXIV_SOURCE_ID}",
            "per-page": limit,
        }
    )
    data = _get_json(f"https://api.openalex.org/works?{params}", budget)
    recs = [_openalex_work_to_record(w) for w in data.get("results", [])]
    for r in recs:
        r.source = "chemrxiv"
    return recs


def fetch_openalex(query: str, limit: int, budget: Budget) -> list[RawRecord]:
    params = urllib.parse.urlencode({"search": query, "per-page": limit})
    data = _get_json(f"https://api.openalex.org/works?{params}", budget)
    return [_openalex_work_to_record(w) for w in data.get("results", [])]


def fetch_openalex_journals(query: str, limit: int, budget: Budget, from_year: int = 2018) -> list[RawRecord]:
    """OpenAlex filtrado a revistas clave de polimorfismo (CGD, CrystEngComm, Acta Cryst B, IUCrJ, Mol. Pharm.)."""
    params = urllib.parse.urlencode(
        {
            "search": query,
            "filter": f"primary_location.source.issn:{CRYST_ISSNS},from_publication_date:{from_year}-01-01",
            "per-page": limit,
        }
    )
    data = _get_json(f"https://api.openalex.org/works?{params}", budget)
    return [_openalex_work_to_record(w) for w in data.get("results", [])]


def fetch_datacite(query: str, limit: int, budget: Budget) -> list[RawRecord]:
    """DataCite: cubre Figshare, Zenodo, Dryad, Mendeley Data, etc."""
    params = urllib.parse.urlencode({"query": query, "page[size]": limit})
    data = _get_json(f"https://api.datacite.org/dois?{params}", budget)
    records: list[RawRecord] = []
    for item in data.get("data", []):
        a = item.get("attributes", {})
        titles = a.get("titles") or [{}]
        title = strip_html(titles[0].get("title", ""))
        descs = " ".join(strip_html(d.get("description", "")) for d in (a.get("descriptions") or []))
        doi = a.get("doi")
        records.append(
            RawRecord(
                record_id=f"datacite_{(doi or item.get('id', 'unknown')).replace('/', '_')}",
                source="datacite",
                title=title,
                text=f"{title}\n\n{descs}".strip(),
                doi=doi,
                url=a.get("url") or (f"https://doi.org/{doi}" if doi else None),
            )
        )
    return records


def fetch_semanticscholar(query: str, limit: int, budget: Budget) -> list[RawRecord]:
    """Semantic Scholar (b\u00fasqueda por palabras; se eliminan operadores booleanos)."""
    plain = re.sub(r"\b(AND|OR|NOT)\b|[()\"]", " ", query)
    plain = re.sub(r"\s+", " ", plain).strip()
    params = urllib.parse.urlencode(
        {"query": plain, "limit": limit, "fields": "title,abstract,externalIds,year,openAccessPdf"}
    )
    data = _get_json(f"https://api.semanticscholar.org/graph/v1/paper/search?{params}", budget)
    records: list[RawRecord] = []
    for p in data.get("data", []) or []:
        ext = p.get("externalIds") or {}
        doi = ext.get("DOI")
        title = strip_html(p.get("title", ""))
        records.append(
            RawRecord(
                record_id=f"s2_{p.get('paperId', 'unknown')}",
                source="semanticscholar",
                title=title,
                text=f"{title}\n\n{strip_html(p.get('abstract') or '')}".strip(),
                doi=doi,
                url=f"https://doi.org/{doi}" if doi else None,
                pmcid=f"PMC{ext['PubMedCentral']}" if ext.get("PubMedCentral") else None,
            )
        )
    return records


def cod_lookup(name: str, budget: Budget, max_hits: int = 5) -> dict[str, Any]:
    """Cruce con la Crystallography Open Database por nombre (NO sustituye a la CSD)."""
    params = urllib.parse.urlencode({"text": name, "format": "json"})
    try:
        data = json.loads(_get(f"https://www.crystallography.net/cod/result?{params}", budget).decode("utf-8"))
    except RuntimeError:
        raise
    except Exception as exc:
        return {"consultado": False, "error": str(exc)[:120]}
    hits = [
        {k: h.get(k) for k in ("file", "formula", "commonname", "chemname", "a", "b", "c", "beta", "sg", "year")}
        for h in (data if isinstance(data, list) else [])[:max_hits]
    ]
    return {"consultado": True, "n_coincidencias": len(data) if isinstance(data, list) else 0, "ejemplos": hits}


PATENT_PXRD_RE = re.compile(
    r"(X-?ray powder|XRPD|PXRD|diffractogram|2\s*[θ\u03b8]|two-theta|2-theta|Cu\s*K|crystalline form|polymorph)",
    re.I,
)
LAMBDA_EXPLICIT_RE = re.compile(
    r"(?:[λ\u03bb]\s*=|wavelength(?:\s+of)?(?:\s*[:=])?)\s*(0\.\d{3,5}|1\.\d{3,5})\s*(?:Å|A\b|angstrom|nm)?",
    re.I,
)
LAMBDA_CU_MO_RE = re.compile(
    r"(1\.5405\d?|1\.5406\d?|1\.5418\d?|1\.5417\d?|0\.7107\d?|0\.7093\d?)\s*(?:Å|A\b|angstrom)",
    re.I,
)


REPO_LINK_RE = re.compile(
    r"(?:https?://(?:dx\.)?doi\.org/10\.(?:5281/zenodo|6084/m9\.figshare|15129|17863|5061/dryad|17632|7910/dvn)[^\s,;)\]]+|"
    r"10\.(?:5281/zenodo|6084/m9\.figshare|15129|17863|5061/dryad|17632|7910/dvn)[^\s,;)\]]+|"
    r"https?://zenodo\.org/records?/\d+|https?://figshare\.com/\S+|https?://osf\.io/[a-z0-9]+)",
    re.I,
)
PXRD_SI_RE = re.compile(
    r"(?:(?:supporting information|supplementary|table\s*s\d+|fig(?:ure)?\.?\s*s\d+).{0,120}(?:pxrd|xrpd|powder\s+x-?ray|diffractogram)|"
    r"(?:pxrd|xrpd|powder\s+x-?ray|diffractogram).{0,120}(?:supporting information|supplementary|table\s*s\d+|fig(?:ure)?\.?\s*s\d+))",
    re.I,
)
PXRD_FIG_RE = re.compile(
    r"(?:(?:fig(?:ure)?\.?\s*\d+).{0,100}(?:pxrd|xrpd|powder\s+x-?ray|diffractogram)|"
    r"(?:pxrd|xrpd|powder\s+x-?ray|diffractogram).{0,100}(?:fig(?:ure)?\.?\s*\d+))",
    re.I,
)


def extract_pxrd_data_clues(text: str) -> dict[str, Any]:
    """Detecta enlaces a repositorios y menciones a figuras/SI con PXRD en el texto."""
    if not text:
        return {"repositorios": [], "pxrd_en_si": False, "pxrd_en_figura": False, "ejemplos": []}
    repos = sorted({m.group(0).rstrip(".,);]") for m in REPO_LINK_RE.finditer(text)})[:5]
    si_matches = list(PXRD_SI_RE.finditer(text))
    fig_matches = list(PXRD_FIG_RE.finditer(text))
    ejemplos = [m.group(0).strip()[:160] for m in (si_matches[:1] + fig_matches[:1])]
    return {
        "repositorios": repos,
        "pxrd_en_si": bool(si_matches),
        "pxrd_en_figura": bool(fig_matches),
        "ejemplos": ejemplos,
    }


def extract_wavelength(text: str) -> tuple[float | None, str | None]:
    """Extrae (lambda_angstrom, radiacion) de forma determinista desde texto/texto completo."""
    if not text:
        return None, None
    rad: str | None = None
    if re.search(r"synchrotron", text, re.I):
        rad = "synchrotron"
    elif re.search(r"Cu\s*K\s*(?:α|alpha|a)\s*1\b", text, re.I):
        rad = "Cu Kα1"
    elif re.search(r"Cu\s*K\s*(?:α|alpha|a)\b", text, re.I):
        rad = "Cu Kα"
    elif re.search(r"Mo\s*K\s*(?:α|alpha|a)\s*1\b", text, re.I):
        rad = "Mo Kα1"
    elif re.search(r"Mo\s*K\s*(?:α|alpha|a)\b", text, re.I):
        rad = "Mo Kα"

    for rx in (LAMBDA_EXPLICIT_RE, LAMBDA_CU_MO_RE):
        m = rx.search(text)
        if m:
            try:
                val = float(m.group(1))
                if 0.1 <= val <= 3.0:
                    return val, rad
            except ValueError:
                pass

    # Fallback por tipo de radiación estándar si no se dio el número explícito
    defaults = {"Cu Kα1": 1.54056, "Cu Kα": 1.54184, "Mo Kα1": 0.70930, "Mo Kα": 0.71073}
    if rad in defaults:
        return defaults[rad], rad
    return None, rad


def _normalize_patent_id(raw: str) -> str:
    raw = raw.strip()
    m = re.search(r"patents\.google\.com/patent/([A-Z0-9]+)", raw, re.I)
    return (m.group(1) if m else raw).upper()


def fetch_patent(patent_id_or_url: str, budget: Budget) -> RawRecord:
    """Descarga una patente de Google Patents y extrae texto + fragmentos PXRD."""
    pid = _normalize_patent_id(patent_id_or_url)
    url = f"https://patents.google.com/patent/{pid}/en"
    raw_html = _get(url, budget, timeout=45).decode("utf-8", errors="replace")

    t_m = re.search(r"<title>(.*?)</title>", raw_html, re.S | re.I)
    title = strip_html(t_m.group(1)) if t_m else pid
    title = re.sub(r"\s*-\s*Google Patents\s*$", "", title).strip()

    a_m = re.search(r'<meta\s+name="DC\.description"\s+content="(.*?)"', raw_html, re.S | re.I)
    abstract = strip_html(a_m.group(1)) if a_m else ""

    fulltext = strip_html(raw_html)
    # Extrae fragmentos relevantes (unsolved + PXRD/tablas 2theta)
    snippets = extract_snippets(fulltext, window=350, max_snippets=3)
    last_end = -1
    for m in PATENT_PXRD_RE.finditer(fulltext):
        if m.start() < last_end:
            continue
        s = max(0, m.start() - 250)
        e = min(len(fulltext), m.end() + 550)
        snippets.append(fulltext[s:e].strip())
        last_end = e
        if len(snippets) >= 8:
            break

    return RawRecord(
        record_id=f"patent_{pid}",
        source="google_patents",
        title=title,
        text=f"{title}\n\n{abstract}".strip(),
        doi=None,
        url=url,
        fulltext=fulltext,
        snippets=snippets,
    )


def enrich_abstract_crossref(record: RawRecord, budget: Budget) -> bool:
    """Completa abstracts faltantes (frecuente en OpenAlex para ACS/Elsevier) vía Crossref y Europe PMC público."""
    if not record.doi or record.source in ("zenodo", "datacite", "google_patents"):
        return False
    # Solo si el registro no tiene abstract real
    if len(record.text) > len(record.title) + 30:
        return False
    url = f"https://api.crossref.org/works/{urllib.parse.quote(record.doi, safe='/')}"
    abstract = ""
    try:
        data = _get_json(url, budget)
        abstract = strip_html((data.get("message") or {}).get("abstract") or "")
    except RuntimeError:
        raise
    except Exception:
        pass
    if not abstract:
        # Fallback: metadata pública de Europe PMC (incluye abstracts de artículos de pago indexados en PubMed)
        q = urllib.parse.urlencode({"query": f'DOI:"{record.doi}"', "format": "json", "pageSize": 1, "resultType": "core"})
        try:
            ep = _get_json(f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{q}", budget)
            res = ep.get("resultList", {}).get("result", [])
            if res:
                abstract = strip_html(res[0].get("abstractText") or "")
        except RuntimeError:
            raise
        except Exception:
            pass
    if not abstract:
        return False
    record.text = f"{record.title}\n\n{abstract}".strip()
    return True


def resolve_pmcid(record: RawRecord, budget: Budget) -> None:
    """Busca el PMCID (solo open access) de un registro por su DOI."""
    if record.pmcid or not record.doi or record.source in ("zenodo", "datacite"):
        return
    q = urllib.parse.urlencode(
        {"query": f'DOI:"{record.doi}" AND OPEN_ACCESS:y', "format": "json", "pageSize": 1}
    )
    try:
        data = _get_json(f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{q}", budget)
    except RuntimeError:
        raise
    except Exception:
        return
    res = data.get("resultList", {}).get("result", [])
    if res and res[0].get("pmcid"):
        record.pmcid = res[0]["pmcid"]


def fetch_fulltext_europepmc(record: RawRecord, budget: Budget) -> None:
    """Descarga el texto completo (solo OA con PMCID) con respaldo automático en NCBI eutils."""
    if not record.pmcid:
        return
    xml = ""
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{record.pmcid}/fullTextXML"
    try:
        xml = _get(url, budget, timeout=15, retries=1).decode("utf-8", errors="replace")
    except RuntimeError:
        raise
    except Exception:
        # Respaldo rápido en NCBI PMC si Europe PMC tarda o falla
        pmc_num = re.sub(r"^PMC", "", record.pmcid, flags=re.I)
        ncbi_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={pmc_num}"
        try:
            xml = _get(ncbi_url, budget, timeout=20, retries=1).decode("utf-8", errors="replace")
        except RuntimeError:
            raise
        except Exception:
            return
    if not xml:
        return
    text = strip_html(xml)
    record.fulltext = text
    record.snippets = extract_snippets(text)


def extract_snippets(text: str, window: int = 350, max_snippets: int = 6) -> list[str]:
    """Fragmentos alrededor de frases de 'estructura no resuelta'."""
    out: list[str] = []
    last_end = -1
    for m in UNSOLVED_RE.finditer(text):
        if m.start() < last_end:
            continue
        s = max(0, m.start() - window)
        e = min(len(text), m.end() + window)
        out.append(text[s:e].strip())
        last_end = e
        if len(out) >= max_snippets:
            break
    return out


def dedupe(records: list[RawRecord]) -> list[RawRecord]:
    """Elimina duplicados por DOI (conserva el primero, que suele tener ficheros/texto)."""
    seen: set[str] = set()
    out: list[RawRecord] = []
    for r in records:
        title_key = "t:" + re.sub(r"[^a-z0-9]+", "", r.title.lower())[:80]
        keys = {(r.doi or r.record_id).lower(), title_key}
        if keys & seen:
            continue
        seen |= keys
        out.append(r)
    return out
