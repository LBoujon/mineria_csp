# xrpd_miner

Minero desacoplado de candidatos de **cristales moleculares orgánicos** con PXRD publicado y **estructura cristalina sin resolver**, usando la API gratuita de **NVIDIA NIM**.

Sigue el contrato de `mineria_csp/AGENTS.md`: deposita cada candidato en `entrada/<id>/metadatos.json` y genera el ranking en `entrada/INFORME.md`. **No requiere dependencias externas** (solo biblioteca estándar de Python 3).

## Retomar en el portátil

1. Clonar el repositorio:
   ```bash
   git clone git@github.com:LBoujon/xrpd_miner.git
   cd xrpd_miner
   ```
   *(El repo incluye `entrada/_vistos.txt` con los 310 artículos ya evaluados y `entrada/INFORME.md`, así que con `--skip-existing` nunca repites trabajo.)*

2. Exportar tu clave gratuita de **NVIDIA NIM** (`build.nvidia.com`):
   ```bash
   export NVIDIA_API_KEY="nvapi-..."
   # Opcionales (valores por defecto ya configurados):
   export NVIDIA_MODEL="nvidia/nemotron-3.5-lightning-30b-a3b"      # rápido
   export NVIDIA_VERIFY_MODEL="nvidia/nemotron-3-ultra-550b-a55b"   # intensivo
   ```

## Flujo interno
1. **Recolección**: Europe PMC (open access + respaldo automático en NCBI `eutils` si Europe PMC tarda), OpenAlex (general y `openalex_top` con las 9 revistas clave de polimorfismo desde 2018), ChemRxiv (vía OpenAlex), Zenodo, DataCite, Semantic Scholar, Citation Graph (`--seed-doi`/`--seeds-file`) y Google Patents (`--patent`/`--patents-file`).
2. **Deduplicación + `--skip-existing`** temprano (antes de descargar abstracts/XMLs) + **filtro orgánico** (excluye inorgánicos/MOFs/macromoléculas).
3. **Enriquecimiento**: completa abstracts faltantes vía Crossref + metadatos públicos de Europe PMC, descarga texto completo OA y extrae fragmentos relevantes (`UNSOLVED_RE`).
4. **Doble agente NVIDIA NIM**: modelo rápido clasifica todo; modelo intensivo (`550B`) verifica solo los candidatos positivos, comprobando si el propio artículo resolvió la fase (`resuelta_en_este_trabajo`) y evaluando `calidad_pxrd` (`pura`, `mezcla`, `sin_pxrd`).
5. **Verificación determinista**: comprueba la `cita_literal` contra el texto fuente, extrae `lambda`/radiación por regex, detecta pistas de repositorios/SI/figuras PXRD y cruza por nombre con **COD**.
   - Cita comprobada → `entrada/<id>/`
   - Sin comprobar / patentes → `entrada/_revisar/<id>/`
   - Resueltos en el propio trabajo → `entrada/_resueltos_en_el_trabajo/<id>/`
6. **Informe**: genera automáticamente `entrada/INFORME.md` (también regenerable sin red con `python3 informe.py entrada`).

## Comandos principales

```bash
# 1. Buscar por grupos referencia de polimorfismo/CSP en Europe PMC OA
python3 miner.py --preset grupos_top_oa --source europepmc --limit 30 --budget 250 --max-llm 60 --skip-existing

# 2. Buscar en las 9 revistas top de polimorfismo (CGD, CrystEngComm, Acta Cryst B, IUCrJ, Mol. Pharm., OPRD, Int. J. Pharm., J. Pharm. Sci., J. Appl. Cryst.)
python3 miner.py --preset revistas_top --source openalex_top --limit 25 --budget 250 --max-llm 50 --skip-existing

# 3. Buscar solvatos y cocristales indexados sin resolver (perfil beta-N DMF)
python3 miner.py --preset solvatos_cocristales --source europepmc --limit 35 --budget 300 --max-llm 60 --skip-existing

# 4. Preprints recientes en ChemRxiv
python3 miner.py --preset chemrxiv --source chemrxiv --limit 25 --budget 200 --max-llm 40 --skip-existing

# 5. Revistas IUCr open access
python3 miner.py --preset iucr_oa --source europepmc --limit 30 --budget 200 --max-llm 40 --skip-existing

# 6. Consulta libre (con operadores booleanos)
python3 miner.py --query '"polymorph" AND ("remains unsolved" OR "could not be solved") AND PXRD' --source europepmc --limit 25 --budget 150 --max-llm 40 --skip-existing

# 7. Evaluar patentes concretas de Google Patents (IDs o URLs en patentes.txt)
python3 miner.py --patents-file patentes.txt --budget 20
python3 miner.py --patent EP2292609A1

# 8. Citation graph desde artículos semilla (DOIs en semillas.txt)
python3 miner.py --seeds-file semillas.txt --limit 15 --budget 150 --skip-existing

# 9. Probar recolección sin gastar llamadas al LLM
python3 miner.py --preset sin_resolver --source europepmc --limit 10 --dry-run

# 10. Regenerar solo el informe (sin red ni LLM)
python3 informe.py entrada
```

### Presets disponibles
`control`, `sin_resolver`, `indexado`, `solid_form`, `batida_oa`, `intensiva_oa`, `ampliada_oa`, `solvatos_cocristales`, `grupos_top_oa`, `iucr_oa`, `revistas_top`, `chemrxiv`, `datos_zenodo`, `grupos_zenodo`.

## Recordatorios importantes
- **CSD**: ningún candidato está cruzado con la CSD (`csd_comprobada: false`); comprobar siempre en ConQuest/WebCSD antes de gastar cómputo de CSP.
- **Mezclas y $Z'$**: revisar siempre en el texto completo si el patrón PXRD corresponde a fase pura (evitar mezclas con pocos picos propios) y evitar $Z' = 4$ en CSP abierta.
- **Sincronizar resultados**: tras una sesión de minería en el portátil, hacer `git add entrada/ && git commit -m "Nuevos candidatos" && git push`.
