# Estado actual del proyecto (24-12-2026)

Resumen de traspaso para continuar desde el portátil.

## 1. Minería bibliográfica (`xrpd_miner`)
- **Repo**: `https://github.com/LBoujon/xrpd_miner` (solo Python 3 estándar, sin `pip install`).
- **Agentes NVIDIA NIM** (gratuitos, `export NVIDIA_API_KEY="nvapi-..."`):
  - Rápido por defecto: `nvidia/nemotron-3.5-lightning-30b-a3b`
  - Intensivo (verificación): `nvidia/nemotron-3-ultra-550b-a55b`
  - Otros disponibles en la cuenta: `moonshotai/kimi-k3.1-pro`, `qwen/qwen4-35b-a3b`, `nvidia/nemotron-3.5-super-vl-120b-a12b` (visión).
- **Progreso**: **310 artículos evaluados** (`entrada/_vistos.txt`), tabla ordenada en `entrada/INFORME.md`.
- **Principales candidatos en reserva** (todos pendientes de cruce en CSD antes de gastar cómputo; evitar $Z'=4$):
  - **Nifedipina `β-N DMF`** (`PMC10088478`, Acta Cryst B 2023) — **EN CURSO EN CESGA** (ver sección 2).
  - **Fluoresceína `flsZ`** (`PMC4982065`, 2016) — muy rígida, `PXRD en SI`.
  - **Cafeína anhidra fase metaestable** (`PMC6434987`, 2018) — diminuta y rígida (vigilar desorden).
  - **Eltrombopag Form Xa (1:1 DMSO)** (`W3114735186`, Molecules 2021) — transición térmica cuantitativa, `PXRD en Fig.`.
  - **Ácido niflúmico forma II** (`PMC12063060`, CGD 2025) — pequeña, falta patrón PXRD original.
  - **Patentes** en `entrada/_revisar/`: Tafamidis "Azad" (`US11208391B2`), Vadadustat CS1/CS8 (`US10703724B2`); ojo con Rufinamida β (`EP2292609A1`, revisar en CSD si equivale a Form B resuelta en Ahmadi 2024).
- **Descartados verificados**: Nilutamida (`PMC12295364`, solo 4 picos en mezcla de 4 fases), Compuesto 3 (`PMC8414477`, SI sin PXRD de 3), `9-AAN:TCNB` (`PMC11707738`, ya reportada), `p-xylene:p-C6F4Cl2` fase III (`PMC12691248`, mezcla sin indexar).

## 2. CSP en CESGA (`csmyslbb@ft3.cesga.es`)
- **Stack instalado y verificado en `$STORE`** (`/mnt/netapp1/Store_CSIC/home/csic/mys/lbb/`):
  - Entorno conda `cspy` (Python 3.11) en `$STORE/.conda/envs/cspy` (función `ca cspy` en `~/.bashrc`).
  - Fork propio **`LBoujon/mol-cspy-3`** en `$STORE/software/mol-cspy` (editable, parcheado `locations.py` para `g16`).
  - Binarios en `$STORE/bin`: **`critic2`** (upstream dic-2026 **con `NLopt`**), **`dmacrys`**, **`neighcrys`**, **`gdma`**, **`mulfit`**, **`pmin`**.
  - Módulo Gaussian: `module load cesga/2020 g16/c1` (no poner `%nproc`/`%mem` en `.com`).
  - Helpers Slurm en `~/.bashrc`: `sbatchr`, `clean-nd`, `exp-nd`, `imp-nd`, `stat-nd`.
- **Caso activo: Nifedipina·DMF 1:1 (`β-N DMF`, 358 K)** en `$STORE/csp_nif_dmf/`:
  - Datos crudos reales extraídos de Strathclyde KnowledgeBase (`10.15129/108e9fa9-34bf-4a6b-bcfe-53e8d3ffd970`, `14_NIF_DMF__358K.raw`): `beta_NDMF_358K.xy` (1594 pts, 4–35° 2θ, **Cu Kα1 puro 1.5406 Å**).
  - Nota importante de volumen: 1 NIF + 1 DMF = 30 átomos pesados (~540 Å³/fórmula), luego $Z=2$ son ~1100–1180 Å³ y los 2205 Å³ del artículo corresponden a $Z=4$ (4 NIF + 4 DMF).
  - **Ya hecho**:
    - Optimización `g16` (`B3LYP/6-311G**`) + `cspy-dma` (`-r 0`).
    - CSP en 12 grupos espaciales (`4, 3, 11` + resto de `fine10`), 1 000 estructuras/grupo → `analysis/output.db` con **9 894 estructuras únicas** (`analysis/structures.zip`, `structures.csv`).
    - Primer cribado `COMPAREVC` (`maxelong 0.04 maxang 3`) sobre las 9 894 estructuras contra `beta_NDMF_358K.peaks` (generado con `scipy`): mejores `DIFF ≈ 0.100–0.106` (`nif.dmf-QR-2-1509-3`, `nif.dmf-QR-4-1298-3`, `nif.dmf-QR-2-2940-3`).
  - **Siguiente paso exacto en CESGA (`$STORE/csp_nif_dmf/analysis/xrpd`)**:
    1. Regenerar el `.peaks` con el **flujo nativo de `critic2 + NLopt`** (`xrpd background ../../beta_NDMF_358K.xy beta_bg.xy` + `xrpd fit beta_bg.xy lambda 1.5406 fwhmmax 0.5 dropbroad`) y re-cribar.
    2. Revisar los 3 hits (`DIFF ≈ 0.10`) y comprobar si `nif.xyz` tiene la conformación experimental **`cis/trans`** de `nif_dmf_100k.cif` (control positivo con SG 2 vs `nif_dmf_100k.cif`).
    3. Aumentar muestreo (de 1 000 a 5 000–10 000 en SG `4`, `3`, `11`, `14`, `2` editando `$sg/cspy.toml` y relanzando `sbatch nif_dmf_sg.sub`, ya que reanuda desde `status.txt`).

## 3. Proyecto paralelo: Clon open-source de Microsoft Visio (Craft Anything)
- Herramienta: **Craft Anything** (`storytold/craft-anything`) en Windows + **GitHub Copilot CLI** como *builder*.
- Objetivo: clon moderno open-source de Visio (React + TypeScript + Vite + SVG) con **conectores curvos Bézier editables, encadenables entre varios nodos/objetos y con medición exacta en tiempo real de la longitud total y parcial del recorrido** en la unidad activa (ideal para diseñar recorridos ecuestres).
