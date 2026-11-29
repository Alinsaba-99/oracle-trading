# Oracle Distillazione — Piano P2 (Fase 1 + Fase 2) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rendere il confine produzione/laboratorio un artefatto eseguibile — una regola dichiarata in `config/boundary.yaml` che genera la propria lista di esclusione, due contratti CI che la fanno rispettare — e ripulire la fisica, i documenti e gli script che oggi rendono quel confine illeggibile.

**Architecture:** Il confine si **dichiara** (elenco esplicito di esclusione) ma la parte che drift-a — i 40 moduli di `analytics/strategy/` — si **genera** dai root del percorso di produzione. Un solo motore di misura (`scripts/measure/boundary.py`) produce sia la lista sia la partizione, e tre test la tengono onesta: partizione totale, zero archi dentro→fuori, snapshot rigenerato a mano. Sopra ci stanno i due contratti: **A** (nessun modulo dentro importa un modulo fuori) e **B** (il percorso ordini non importa il piano intelligence né la ricerca). Poi l'igiene: ciò che non è nel confine si riconosce perché è leggibile — documenti indicizzati, script con una regola di ammissione, niente shell vuote.

**Tech Stack:** Python 3.12, pytest, polars, uv, import-linter, ruff, mypy --strict. Nessuna dipendenza nuova (`pyyaml` è già una dipendenza del progetto).

**Spec:** `docs/superpowers/specs/2026-09-17-oracle-distillation-design.md` (commit `889c108`, amendato il 2026-09-17 con §1.5 e §2.2) — §1.4 (ampiezza del confine), §2.1 (i due contratti), §3 Fase 1 e Fase 2, §3.1 (P2), §5 (guardrail del run).

## Global Constraints

- **Il confine si genera, non si mantiene.** La lista dei moduli off-path di `analytics/strategy/` viene da `production_roots` in `config/boundary.yaml`. Nessun test, nessun file di configurazione e nessun modulo di codice contiene una lista scritta a mano di moduli `analytics.strategy.*`. Un test lo verifica (`test_rule_has_no_handwritten_strategy_list`).
- **Deviazione dichiarata da spec §1.4: `application/` sta DENTRO il confine.** La spec §1.4 lo elenca fuori (129 LOC), ma `execution/order_manager/intent_bridge.py:7` lo importa e `execution` è dentro: tenerlo fuori renderebbe il Contratto A violato **per costruzione**. `application/contracts` è il package di contratti puri (importa zero first-party, già garantito da un contratto CI esistente) — è il posto naturale di `OrderIntent`. La deviazione è documentata in `config/boundary.yaml` e pinnata da `test_application_is_inside`.
- **Fase 1 non cambia semantica.** Solo spostamenti (dietro `git mv`, quindi dietro tag), `.gitignore`, consolidamento documentale, misurazioni. **Nessuna cancellazione di documenti** — i report sono l'evidenza dei verdetti (§2.2).
- **Vietato toccare `policy/prop_firm/fixtures.py`** in questo piano (PROJECT.md: serve un ADR). Il popolamento di `allowed_products` è materia di P3.
- **Vietato `git push`, merge su `main`, `git branch -D`, `git worktree remove`** nel run autonomo (§5). Task 10 consegna i comandi, non li esegue.
- **`pytest tests/` resta verde a ogni task.** Il criterio di uscita della Fase 2 è: i due contratti passano **e** i 3.681 test restano verdi. Baseline misurata: `3681 passed, 7 skipped, 0 failed` in 4m25s.
- La allowlist lean-ctx blocca heredoc, `python3 -c`, `$(…)`, `find -exec`, e spezza i comandi contenenti `|` dentro un pattern quotato (per le regex usare classi di caratteri, non alternanza: `[x~!-]`, mai `x|~`). **Ogni script di supporto si scrive su file e poi si esegue.**
- Commit message in italiano, formato `tipo(scope): descrizione`, con la riga `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>` in coda.

### Numeri di partenza (misurati, non stimati)

Riproducibili con `uv run python scripts/measure/boundary.py` dopo Task 1-2. Al commit `f3d5edd`:

| | |
|---|---|
| Moduli dentro il confine | **328** — 48.207 LOC |
| Moduli fuori | **454** — 97.195 LOC |
| di cui off-path `analytics/strategy/` (generati) | **35** — 9.850 LOC |
| on-path `analytics/strategy/` | **4** |
| Archi dentro → fuori (Contratto A) | **7**, in due grappoli |
| Closure di `apps.cli.main` | 143 moduli / 19.888 LOC |
| Closure di `apps.cli.trade_commands` | 24 moduli / 3.867 LOC |

I 7 archi da chiudere, per intero (generati da `.scratch/boundary3.py`, che Task 1 promuove):

```
agents.genetic.adapter      -> genetics.genome.signal                     (371 LOC)
agents.genetic.adapter      -> genetics.genome.parameters                 (126 LOC)
agents.genetic.strategist   -> genetics.engine                            (397 LOC)
agents.genetic.strategist   -> genetics.genome.signal                     (371 LOC)
apps.cli.paper_commands     -> scripts.run_g6_wp2_100_sessions            (298 LOC)
apps.cli.paper_commands     -> scripts.run_g6_wp2_paper_sessions          (610 LOC)
apps.cli.paper_commands     -> analytics.strategy.edge_ensemble_v2        (211 LOC)
```

Due grappoli, due cause, due task: Task 3 (il CLI di laboratorio) e Task 4 (`agents/genetic` è codice di `genetics`).

---

## File Structure

| File | Responsabilità | Azione |
|---|---|---|
| `scripts/measure/__init__.py` | package dei tool di misura | Crea |
| `scripts/measure/boundary.py` | la regola del confine: carica, classifica, trova gli archi, scrive lo snapshot | Crea |
| `scripts/measure/census.py` | censimento LOC per file e per top-dir | Crea |
| `scripts/measure/dirloc.py` | LOC + conteggio file per una lista di directory | Crea |
| `config/boundary.yaml` | il confine **dichiarato** — input della regola | Crea |
| `config/boundary.snapshot.json` | il confine **generato** — lista off-path + conteggi + archi | Crea (generato) |
| `apps/cli/lab.py` | entrypoint `oracle-lab`: backtest, agent, paper | Crea |
| `apps/cli/main.py` | entrypoint `oracle`: config, plugins, nats, trade | Modifica |
| `pyproject.toml` | `[project.scripts]` + i due contratti import-linter + `root_packages` | Modifica |
| `agents/genetic/*` → `genetics/agents/*` | il codice del GA non è un agente: è genetica | Sposta |
| `application/contracts/__init__.py` | ospita `OrderIntent`, il contratto condiviso del percorso ordini | Modifica |
| `analytics/strategy/lane_b_adapter.py` | smette di importare `execution`; parla contratti | Modifica |
| `execution/paper_orchestrator.py` | ri-esporta `OrderIntent` da `application.contracts` | Modifica |
| `Makefile` | target `contracts` e `boundary`; scope mypy allineato ai package reali | Modifica |
| `tests/unit/test_measure_boundary.py` | il motore di misura, su un repo sintetico | Crea |
| `tests/unit/test_boundary_manifest.py` | il confine dichiarato, sul repo vero | Crea |
| `tests/unit/test_cli_split.py` | `oracle` non raggiunge niente fuori dal confine | Crea |
| `tests/unit/test_boundary_closure.py` | **Contratto A**: zero archi dentro→fuori | Crea |
| `tests/unit/test_order_path_contract.py` | **Contratto B**: il percorso ordini è isolato | Crea |
| `tests/unit/test_backlog_split.py` | nessun item di backlog perso nello split | Crea |
| `docs/INDEX.md` | cosa è canonico e cosa è storico | Crea |
| `docs/archive/` | documenti storici, mai cancellati | Crea |
| `docs/backlog/*.md` | BACKLOG.md spezzato per area | Crea |
| `scripts/archive/` | i 100 script di sprint conclusi, spostati e non cancellati | Crea |
| `tests/unit/test_scripts_admission.py` | la regola di ammissione a `scripts/` | Crea |

---

## Task 1: `scripts/measure/` — il motore di misura

**Perché:** la spec §0 lo mette come condizione di validità di sé stessa — `.scratch/` è gitignored, quindi oggi «misurato» è un'affermazione non verificabile da chiunque non sia già seduto su questa macchina. Senza questo task, ogni numero di §1.4 e ogni numero di questo piano è un'anatra.

**Files:**
- Create: `scripts/measure/__init__.py`
- Create: `scripts/measure/boundary.py`
- Create: `scripts/measure/census.py`
- Create: `scripts/measure/dirloc.py`
- Test: `tests/unit/test_measure_boundary.py` (crea)

**Interfaces:**
- Consumes: niente (è il primo task).
- Produces:
  - `module_name(path: Path, repo_root: Path) -> str` — nome puntato, `__init__` collassato;
  - `load_modules(repo_root: Path) -> dict[str, Path]` — modulo → path, con `SKIP_DIRS` esclusi;
  - `import_graph(mods: dict[str, Path], repo_root: Path) -> dict[str, set[str]]` — archi intra-repo;
  - `closure(graph, roots, known) -> tuple[set[str], list[str]]` — (raggiunti, root mancanti);
  - `BoundaryRule` (frozen dataclass) con `.from_yaml(path)`, `.classify(mods, graph) -> tuple[frozenset[str], frozenset[str]]`, `.crossings(mods, graph) -> tuple[tuple[str, str], ...]`, `.off_path_strategy(mods, graph) -> list[str]`;
  - `REPO_ROOT: Path`, `CONFIG_PATH: Path`, `SNAPSHOT_PATH: Path`;
  - `load_rule() -> BoundaryRule`, `measure(repo_root) -> dict[str, object]`.

- [ ] **Step 1: Write the failing test**

Creare `tests/unit/test_measure_boundary.py`:

```python
"""Il motore di misura del confine (spec §1.4, §0).

La regola si testa su un repo sintetico, non su questo: un test che misura
il repo reale fallisce quando il repo cambia, e allora non distingue "la
regola è rotta" da "il repo è cambiato". Qui il repo è di quattro file e
la risposta giusta è una sola.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.measure.boundary import BoundaryRule, closure, import_graph, load_modules, module_name


def _write(root: Path, rel: str, body: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


@pytest.fixture
def toy_repo(tmp_path: Path) -> Path:
    """core/ (kernel) — analytics/strategy/{on_path,off_path} — scripts/.

    `run_prod` raggiunge solo `signals`, quindi `lorentzian` è off-path.
    """
    _write(tmp_path, "core/__init__.py")
    _write(tmp_path, "core/kernel.py")
    _write(tmp_path, "analytics/__init__.py")
    _write(tmp_path, "analytics/strategy/__init__.py")
    _write(tmp_path, "analytics/strategy/signals.py", "from core.kernel import K\n")
    _write(tmp_path, "analytics/strategy/lorentzian.py", "from core.kernel import K\n")
    _write(tmp_path, "analytics/strategy/sweep.py", "from analytics.strategy.lorentzian import L\n")
    _write(tmp_path, "genetics/__init__.py")
    _write(tmp_path, "genetics/engine.py")
    _write(tmp_path, "scripts/__init__.py")
    _write(tmp_path, "scripts/run_prod.py", "from analytics.strategy.signals import S\n")
    _write(tmp_path, "scripts/run_genetics.py", "from genetics.engine import E\n")
    return tmp_path


@pytest.fixture
def toy_rule(tmp_path: Path) -> BoundaryRule:
    return BoundaryRule(
        inside_packages=("core", "analytics", "scripts"),
        outside_dirs=("genetics",),
        outside_modules=(),
        production_roots=("scripts.run_prod",),
    )


# ---------------------------------------------------------------------------
# module_name / load_modules
# ---------------------------------------------------------------------------


def test_module_name_collapses_init(tmp_path: Path) -> None:
    _write(tmp_path, "core/domain/__init__.py")
    assert module_name(tmp_path / "core/domain/__init__.py", tmp_path) == "core.domain"


def test_module_name_keeps_plain_file_name(tmp_path: Path) -> None:
    _write(tmp_path, "core/kernel.py")
    assert module_name(tmp_path / "core/kernel.py", tmp_path) == "core.kernel"


def test_load_modules_skips_venv_and_caches(toy_repo: Path) -> None:
    _write(toy_repo, ".venv/lib/site-packages/requests.py")
    _write(toy_repo, "__pycache__/junk.py")
    _write(toy_repo, ".lint_venv/lib/pytest.py")
    mods = load_modules(toy_repo)
    assert "requests" not in mods
    assert "junk" not in mods
    assert "pytest" not in mods
    assert "core.kernel" in mods


# ---------------------------------------------------------------------------
# import_graph
# ---------------------------------------------------------------------------


def test_from_import_links_the_module_not_the_symbol(toy_repo: Path) -> None:
    """`from core.kernel import K` collega `core.kernel`, non `core.kernel.K`."""
    graph = import_graph(load_modules(toy_repo), toy_repo)
    assert graph["analytics.strategy.signals"] == {"core.kernel"}


def test_relative_import_resolves_against_the_package(toy_repo: Path) -> None:
    _write(toy_repo, "core/relative.py", "from .kernel import K\n")
    graph = import_graph(load_modules(toy_repo), toy_repo)
    assert graph["core.relative"] == {"core.kernel"}


def test_import_of_unknown_module_is_dropped(toy_repo: Path) -> None:
    _write(toy_repo, "core/thirdparty.py", "import numpy\nimport polars as pl\n")
    graph = import_graph(load_modules(toy_repo), toy_repo)
    assert graph.get("core.thirdparty", set()) == set()


# ---------------------------------------------------------------------------
# closure
# ---------------------------------------------------------------------------


def test_closure_walks_transitively(toy_repo: Path, toy_rule: BoundaryRule) -> None:
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    reached, missing = closure(graph, toy_rule.production_roots, mods)
    assert missing == []
    assert "analytics.strategy.signals" in reached
    assert "analytics.strategy.lorentzian" not in reached


def test_closure_follows_the_second_hop(toy_repo: Path) -> None:
    """`sweep` importa `lorentzian`: se un root lo raggiunge, è on-path."""
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    reached, _ = closure(graph, ("scripts.run_prod", "analytics.strategy.sweep"), mods)
    assert "analytics.strategy.lorentzian" in reached


def test_closure_reports_missing_roots(toy_repo: Path) -> None:
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    _, missing = closure(graph, ("scripts.does_not_exist",), mods)
    assert missing == ["scripts.does_not_exist"]


# ---------------------------------------------------------------------------
# BoundaryRule
# ---------------------------------------------------------------------------


def test_classify_puts_outside_dirs_outside(toy_repo: Path, toy_rule: BoundaryRule) -> None:
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    inside, outside = toy_rule.classify(mods, graph)
    assert "genetics.engine" in outside
    assert "core.kernel" in inside


def test_classify_generates_the_strategy_offpath_list(
    toy_repo: Path, toy_rule: BoundaryRule
) -> None:
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    assert toy_rule.off_path_strategy(mods, graph) == ["analytics.strategy.lorentzian"]


def test_classify_marks_explicit_outside_modules_and_their_children(toy_repo: Path) -> None:
    rule = BoundaryRule(
        inside_packages=("core", "analytics", "apps"),
        outside_dirs=(),
        outside_modules=("apps.cli.lab",),
        production_roots=("scripts.run_prod",),
    )
    _write(toy_repo, "apps/__init__.py")
    _write(toy_repo, "apps/run_lab.py", "from analytics.strategy.lorentzian import L\n")
    _write(toy_repo, "apps/cli/__init__.py")
    _write(toy_repo, "apps/cli/lab.py")
    _write(toy_repo, "apps/cli/lab_parts/__init__.py")
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    inside, outside = rule.classify(mods, graph)
    assert "apps.cli.lab" in outside
    assert "apps.cli.lab_parts" in outside
    assert "apps.cli" in inside
    assert "apps.run_lab" in inside


def test_classify_raises_on_a_renamed_root(toy_repo: Path) -> None:
    """Un root rinominato è un confine che non misura più niente: si ferma."""
    rule = BoundaryRule(
        inside_packages=("core",),
        outside_dirs=(),
        outside_modules=(),
        production_roots=("scripts.renamed",),
    )
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    with pytest.raises(ValueError, match="production_roots non trovati"):
        rule.classify(mods, graph)


def test_partition_is_total_and_disjoint(toy_repo: Path, toy_rule: BoundaryRule) -> None:
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    inside, outside = toy_rule.classify(mods, graph)
    assert inside | outside == set(mods)
    assert inside & outside == set()


def test_crossings_finds_inside_to_outside_edges(toy_repo: Path, toy_rule: BoundaryRule) -> None:
    _write(
        toy_repo,
        "core/bridge.py",
        "from genetics.engine import E\nfrom analytics.strategy.lorentzian import L\n",
    )
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    assert toy_rule.crossings(mods, graph) == (
        ("core.bridge", "analytics.strategy.lorentzian"),
        ("core.bridge", "genetics.engine"),
    )


def test_crossings_is_empty_when_only_outside_imports_outside(
    toy_repo: Path, toy_rule: BoundaryRule
) -> None:
    """`scripts/` è dentro per questo toy_rule, ma `genetics` non lo importa."""
    mods = load_modules(toy_repo)
    graph = import_graph(mods, toy_repo)
    assert toy_rule.crossings(mods, graph) == ()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_measure_boundary.py -q`

Expected: FAIL — `ModuleNotFoundError: No module named 'scripts.measure'`

- [ ] **Step 3: Write `scripts/measure/__init__.py`**

```python
"""Strumenti di misura del repository.

La spec di distillazione (`docs/superpowers/specs/2026-09-17-oracle-distillation-design.md`)
fonda le proprie cifre su questi strumenti. Vivono in `scripts/` e non in
`.scratch/` perché `.scratch/` è gitignored: una misura che solo chi l'ha
prodotta può rifare non è una misura, è un'affermazione.

Non sono entrypoint operativi: sono generatori di artefatti committati
(`config/boundary.snapshot.json`) e di report. La regola di ammissione a
`scripts/` li ammette per il secondo motivo.
"""

from __future__ import annotations

__all__: list[str] = []
```

- [ ] **Step 4: Write `scripts/measure/boundary.py`**

```python
"""Il confine produzione/laboratorio — misurato, non mantenuto a mano.

Spec: `docs/superpowers/specs/2026-09-17-oracle-distillation-design.md` §1.4.

Il confine è «tutto salvo un elenco esplicito di esclusione». La parte
`analytics/strategy/` di quell'elenco è **generata**: un modulo è off-path
quando non è raggiungibile dai `production_roots`. Una lista scritta a mano
drift-a entro un mese, ed è esattamente il modo in cui il repo è arrivato qui.

Uso::

    uv run python scripts/measure/boundary.py              # report leggibile
    uv run python scripts/measure/boundary.py --snapshot   # rigenera lo snapshot
    uv run python scripts/measure/boundary.py --check      # exit 1 se stantio
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config" / "boundary.yaml"
SNAPSHOT_PATH = REPO_ROOT / "config" / "boundary.snapshot.json"

#: Directory mai attraversate: venv, cache, materiale vendored.
SKIP_DIRS = frozenset(
    {
        "__pycache__",
        ".venv",
        ".lint_venv",
        ".omx",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".import_linter_cache",
        "node_modules",
        "trading-os",
    }
)

#: I campi dello snapshot che `--check` confronta. I conteggi LOC sono
#: informativi e cambiano a ogni edit: confrontarli renderebbe il check
#: una tassa, non un guardrail.
CHECKED_KEYS = ("strategy_offpath", "crossings")

__all__ = [
    "CHECKED_KEYS",
    "CONFIG_PATH",
    "REPO_ROOT",
    "SNAPSHOT_PATH",
    "SKIP_DIRS",
    "BoundaryRule",
    "closure",
    "import_graph",
    "load_modules",
    "load_rule",
    "measure",
    "module_name",
    "report",
]


def module_name(path: Path, repo_root: Path) -> str:
    """Nome di modulo puntato per *path*, con `__init__` collassato."""
    rel = path.relative_to(repo_root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def load_modules(repo_root: Path) -> dict[str, Path]:
    """Mappa nome modulo -> path per ogni `.py` first-party sotto *repo_root*."""
    mods: dict[str, Path] = {}
    for path in sorted(repo_root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.relative_to(repo_root).parts):
            continue
        mods[module_name(path, repo_root)] = path
    return mods


def _imports_of(path: Path, repo_root: Path) -> set[str]:
    """Import dichiarati in *path*, normalizzati a nomi puntati."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except (SyntaxError, UnicodeDecodeError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                own = module_name(path, repo_root).split(".")
                if node.level > len(own):
                    continue
                base = own[: len(own) - node.level]
                if node.module:
                    base = base + node.module.split(".")
                if base:
                    found.add(".".join(base))
            elif node.module:
                found.add(node.module)
    return found


def import_graph(mods: dict[str, Path], repo_root: Path) -> dict[str, set[str]]:
    """Grafo degli import intra-repo fra i moduli di *mods*.

    `from x.y import z` collega il modulo `x.y`, non il simbolo `x.y.z`: si
    prova il prefisso più lungo che è un modulo noto, così `from a.b import c`
    collegato a un package reale non sparisce.
    """
    known = set(mods)
    graph: dict[str, set[str]] = defaultdict(set)
    for mod, path in mods.items():
        for raw in _imports_of(path, repo_root):
            parts = raw.split(".")
            for cut in range(len(parts), 0, -1):
                candidate = ".".join(parts[:cut])
                if candidate in known:
                    graph[mod].add(candidate)
                    break
    return {mod: targets for mod, targets in graph.items()}


def closure(
    graph: dict[str, set[str]], roots: Iterable[str], known: Iterable[str]
) -> tuple[set[str], list[str]]:
    """Chiusura transitiva dei *roots*.

    Ritorna ``(raggiunti, root_non_trovati)``. I root mancanti non sono un
    dettaglio: un root rinominato svuota silenziosamente la lista off-path,
    e il confine smette di misurare senza dirlo.
    """
    known_set = set(known)
    seen: set[str] = set()
    stack: list[str] = []
    missing: list[str] = []
    for root in roots:
        if root in known_set:
            stack.append(root)
        else:
            missing.append(root)
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(n for n in graph.get(current, ()) if n not in seen)
    return seen, missing


@dataclass(frozen=True)
class BoundaryRule:
    """Il confine dichiarato in `config/boundary.yaml`."""

    inside_packages: tuple[str, ...]
    outside_dirs: tuple[str, ...]
    outside_modules: tuple[str, ...]
    production_roots: tuple[str, ...]

    @classmethod
    def from_yaml(cls, path: Path) -> BoundaryRule:
        """Carica la regola. Un file malformato solleva, non ritorna vuoto."""
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"{path}: atteso un mapping YAML, trovato {type(raw).__name__}")
        missing = [
            k for k in ("inside_packages", "outside_dirs", "production_roots") if k not in raw
        ]
        if missing:
            raise ValueError(f"{path}: chiavi mancanti: {', '.join(missing)}")
        return cls(
            inside_packages=tuple(raw["inside_packages"]),
            outside_dirs=tuple(raw["outside_dirs"]),
            outside_modules=tuple(raw.get("outside_modules") or ()),
            production_roots=tuple(raw["production_roots"]),
        )

    def _is_explicitly_outside(self, mod: str) -> bool:
        return any(mod == m or mod.startswith(m + ".") for m in self.outside_modules)

    def classify(
        self, mods: dict[str, Path], graph: dict[str, set[str]]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """Partizione ``(dentro, fuori)`` dell'insieme dei moduli."""
        on_path, missing = closure(graph, self.production_roots, mods)
        if missing:
            raise ValueError(
                "production_roots non trovati — un root rinominato è un confine "
                "che non misura più niente: " + ", ".join(missing)
            )
        inside: set[str] = set()
        outside: set[str] = set()
        for mod in mods:
            top = mod.split(".")[0]
            if top in self.outside_dirs or self._is_explicitly_outside(mod):
                outside.add(mod)
            elif top == "analytics" and mod.startswith("analytics.strategy."):
                # Regola generata: off-path = non raggiungibile dai root.
                (inside if mod in on_path else outside).add(mod)
            elif top in self.inside_packages:
                inside.add(mod)
            else:
                outside.add(mod)
        return frozenset(inside), frozenset(outside)

    def crossings(
        self, mods: dict[str, Path], graph: dict[str, set[str]]
    ) -> tuple[tuple[str, str], ...]:
        """Archi dentro -> fuori, in ordine deterministico. Vuoto = chiuso."""
        inside, outside = self.classify(mods, graph)
        return tuple(
            (mod, target)
            for mod in sorted(inside)
            for target in sorted(graph.get(mod, ()))
            if target in outside
        )

    def off_path_strategy(self, mods: dict[str, Path], graph: dict[str, set[str]]) -> list[str]:
        """I moduli di `analytics/strategy/` esclusi, in ordine."""
        _, outside = self.classify(mods, graph)
        return sorted(m for m in outside if m.startswith("analytics.strategy."))


def load_rule(path: Path = CONFIG_PATH) -> BoundaryRule:
    """La regola dichiarata nel repo."""
    return BoundaryRule.from_yaml(path)


def _loc(paths: Iterable[Path]) -> int:
    total = 0
    for path in paths:
        try:
            total += sum(1 for _ in path.open(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
    return total


def measure(repo_root: Path = REPO_ROOT, rule: BoundaryRule | None = None) -> dict[str, object]:
    """Lo snapshot: lista generata, conteggi, archi."""
    active = rule if rule is not None else load_rule()
    mods = load_modules(repo_root)
    graph = import_graph(mods, repo_root)
    inside, outside = active.classify(mods, graph)
    return {
        "strategy_offpath": active.off_path_strategy(mods, graph),
        "inside_modules": len(inside),
        "inside_loc": _loc(mods[m] for m in inside),
        "outside_modules": len(outside),
        "outside_loc": _loc(mods[m] for m in outside),
        "crossings": [list(edge) for edge in active.crossings(mods, graph)],
    }


def report(snapshot: dict[str, object]) -> str:
    """Report leggibile dello snapshot."""
    lines = [
        "confine produzione/laboratorio",
        f"  dentro   {snapshot['inside_modules']:>5} moduli  {snapshot['inside_loc']:>7} LOC",
        f"  fuori    {snapshot['outside_modules']:>5} moduli  {snapshot['outside_loc']:>7} LOC",
        f"  off-path analytics/strategy: {len(snapshot['strategy_offpath'])} moduli",
    ]
    crossings = snapshot["crossings"]
    if crossings:
        lines.append(f"  ARCHI DENTRO -> FUORI: {len(crossings)}")
        lines.extend(f"    {src} -> {dst}" for src, dst in crossings)
    else:
        lines.append("  ARCHI DENTRO -> FUORI: 0 (confine chiuso)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="boundary", description=__doc__)
    parser.add_argument(
        "--snapshot", action="store_true", help="rigenera config/boundary.snapshot.json"
    )
    parser.add_argument("--check", action="store_true", help="exit 1 se lo snapshot è stantio")
    args = parser.parse_args(argv)

    snapshot = measure(REPO_ROOT)
    print(report(snapshot))

    if args.snapshot:
        SNAPSHOT_PATH.write_text(
            json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(f"\nscritto {SNAPSHOT_PATH.relative_to(REPO_ROOT)}")
        return 0

    if args.check:
        if not SNAPSHOT_PATH.exists():
            print(f"\nERRORE: {SNAPSHOT_PATH.relative_to(REPO_ROOT)} non esiste", file=sys.stderr)
            return 1
        committed = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        stale = [k for k in CHECKED_KEYS if committed.get(k) != snapshot.get(k)]
        if stale:
            print(
                f"\nERRORE: il confine è cambiato ({', '.join(stale)}). "
                "Rigenerare con --snapshot e rivedere il diff.",
                file=sys.stderr,
            )
            return 1
        print("\nconfine invariato")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 5: Write `scripts/measure/census.py` and `scripts/measure/dirloc.py`**

Portare `.scratch/census.py` e `.scratch/dirloc.py` in `scripts/measure/`, aggiungendo `from __future__ import annotations`, un docstring di modulo e `main(argv)` con `argparse` (oggi leggono `sys.argv` a mano). Il corpo di conteggio si copia **verbatim**: è già corretto e riscritto introdurrebbe differenze di misura. Unica correzione: aggiungere `.myx_cache`, `.mypy_cache`, `.lint_venv`, `.import_linter_cache` all'insieme `skip` di `census.py` (oggi ne copre solo alcuni) così i due strumenti vedono lo stesso universo.

Non hanno test unitari: sono strumenti di reportistica pura, senza logica di decisione, e il loro output è un numero che si legge. La verifica è lo Step 6.

- [ ] **Step 6: Run the tests and the tool**

Run: `uv run pytest tests/unit/test_measure_boundary.py -q`
Expected: PASS — 16 test.

Run: `uv run python scripts/measure/census.py`
Expected: `py files: ... LOC: ...` e la tabella per top-dir.

Run: `uv run python scripts/measure/dirloc.py . core execution policy analytics`
Expected: una riga per directory, `files` e `LOC`.

- [ ] **Step 7: Commit**

```bash
git add scripts/measure tests/unit/test_measure_boundary.py
git commit -m "feat(P2): strumenti di misura del confine in scripts/measure

La spec fonda le proprie cifre su census/reach/boundary/dirloc, che vivono
in .scratch/ — gitignored. Cosi' com'e', 'misurato' e' un'affermazione che
solo chi l'ha prodotta puo' rifare.

boundary.py espone una BoundaryRule: il confine e' dichiarato in
config/boundary.yaml, e la lista off-path di analytics/strategy/ si genera
dai production_roots invece di essere mantenuta a mano. Un root mancante
solleva invece di svuotare la lista in silenzio."
```

---

## Task 2: il confine dichiarato — `config/boundary.yaml` e lo snapshot

**Files:**
- Create: `config/boundary.yaml`
- Create: `config/boundary.snapshot.json` (generato, committato)
- Test: `tests/unit/test_boundary_manifest.py` (crea)

**Interfaces:**
- Consumes: `load_rule`, `load_modules`, `import_graph`, `measure`, `REPO_ROOT`, `SNAPSHOT_PATH` (Task 1).
- Produces: `config/boundary.yaml` con le chiavi `inside_packages`, `outside_dirs`, `outside_modules`, `production_roots`; `config/boundary.snapshot.json` con le chiavi di `measure()`.

- [ ] **Step 1: Write the failing test**

Creare `tests/unit/test_boundary_manifest.py`:

```python
"""Il confine dichiarato — config/boundary.yaml (spec §1.4).

Il confine non è una convenzione: è un file, e questi test lo tengono onesto.
La lista di esclusione di analytics/strategy/ è *generata* dai production_roots,
quindi il test che conta è quello che rigenera e confronta.
"""

from __future__ import annotations

import json

import pytest

from scripts.measure.boundary import (
    REPO_ROOT,
    SNAPSHOT_PATH,
    import_graph,
    load_modules,
    load_rule,
    measure,
)


@pytest.fixture(scope="module")
def snapshot() -> dict[str, object]:
    return measure(REPO_ROOT)


@pytest.fixture(scope="module")
def rule():  # type: ignore[no-untyped-def]
    return load_rule()


def test_rule_has_no_handwritten_strategy_list(rule) -> None:  # type: ignore[no-untyped-def]
    """La lista off-path non deve essere nel file: si genera."""
    handwritten = [m for m in rule.outside_modules if m.startswith("analytics.strategy")]
    assert handwritten == [], (
        "la lista off-path di analytics/strategy/ si genera dai production_roots "
        "(scripts/measure/boundary.py): nel file drift-a entro un mese"
    )


def test_config_is_not_a_second_source_of_truth(rule) -> None:  # type: ignore[no-untyped-def]
    """`inside_packages` e `outside_dirs` non devono intersecarsi."""
    overlap = set(rule.inside_packages) & set(rule.outside_dirs)
    assert overlap == set(), f"un package non può essere dentro e fuori: {sorted(overlap)}"


def test_production_roots_all_exist(rule) -> None:  # type: ignore[no-untyped-def]
    mods = load_modules(REPO_ROOT)
    missing = [r for r in rule.production_roots if r not in mods]
    assert missing == [], f"production_roots rinominati: {missing}"


def test_application_is_inside(rule) -> None:  # type: ignore[no-untyped-def]
    """Deviazione dichiarata da spec §1.4: `application/` sta dentro.

    `execution/order_manager/intent_bridge.py` importa `application.contracts`
    e `execution` è dentro: tenerlo fuori violerebbe il Contratto A per
    costruzione, non per negligenza.
    """
    assert "application" in rule.inside_packages


def test_partition_is_total_and_disjoint(rule, snapshot) -> None:  # type: ignore[no-untyped-def]
    mods = load_modules(REPO_ROOT)
    graph = import_graph(mods, REPO_ROOT)
    inside, outside = rule.classify(mods, graph)
    assert inside | outside == set(mods)
    assert inside & outside == set()


def test_snapshot_exists_and_matches_the_generated_list(snapshot) -> None:  # type: ignore[no-untyped-def]
    assert SNAPSHOT_PATH.exists(), (
        "manca config/boundary.snapshot.json — generarlo con "
        "`uv run python scripts/measure/boundary.py --snapshot`"
    )
    committed = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    assert committed["strategy_offpath"] == snapshot["strategy_offpath"], (
        "il confine è cambiato: rigenerare lo snapshot e rivedere il diff — "
        "un modulo che entra o esce dal confine è una decisione, non un dettaglio"
    )


def test_snapshot_records_the_crossings(snapshot) -> None:  # type: ignore[no-untyped-def]
    """Gli archi sono registrati anche quando sono zero: è il valore atteso."""
    assert "crossings" in snapshot
    assert isinstance(snapshot["crossings"], list)


def test_measured_size_is_recorded(rule, snapshot) -> None:  # type: ignore[no-untyped-def]
    """Il confine non è vuoto e non è tutto: una misura che dice "tutto dentro"
    o "tutto fuori" è una misura rotta."""
    total = int(snapshot["inside_modules"]) + int(snapshot["outside_modules"])  # type: ignore[arg-type]
    assert int(snapshot["inside_modules"]) > 100  # type: ignore[arg-type]
    assert int(snapshot["outside_modules"]) > 100  # type: ignore[arg-type]
    assert total > 500
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_boundary_manifest.py -q`
Expected: FAIL — `FileNotFoundError` su `config/boundary.yaml`.

- [ ] **Step 3: Write `config/boundary.yaml`**

```yaml
# Il confine produzione/laboratorio — spec §1.4.
#
# Questo file dichiara gli *input* della regola. La lista dei moduli off-path
# di analytics/strategy/ NON è qui: si genera dai production_roots, perché una
# lista scritta a mano in un file di configurazione drift-a entro un mese — ed
# è esattamente il modo in cui il repo è arrivato qui.
#
# Rigenerare lo snapshot:  uv run python scripts/measure/boundary.py --snapshot
# Verificare che sia attuale: uv run python scripts/measure/boundary.py --check

# I package dentro il confine: produzione + piano intelligence.
inside_packages:
  - core
  - market
  - execution
  - policy
  - analytics
  - agents
  - apps
  - alerting
  # DEVIAZIONE DICHIARATA da spec §1.4, che elenca `application/` fuori (129 LOC).
  # `execution/order_manager/intent_bridge.py` importa `application.contracts` e
  # `execution` è dentro: tenerlo fuori violerebbe il Contratto A per costruzione.
  # `application/contracts` è il package di contratti puri (zero import
  # first-party, già garantito dal contratto CI "application contracts import
  # nothing first-party") ed è il posto naturale di un tipo condiviso.
  - application

# Directory fuori dal confine, per costruzione.
outside_dirs:
  - genetics
  - integrations
  - experiments
  - plugins
  - models
  - probe
  - orchestration
  - research
  - audit
  - db
  - infra
  - docker
  - ops
  - scripts
  - tests
  - trading-os

# Moduli esplicitamente fuori, quando il package che li contiene è dentro.
# Popolato in Task 3 (il CLI di laboratorio) e Task 4 (agents/genetic).
outside_modules: []

# I root del percorso di produzione: Lane B -> paper -> qualifica.
# Da qui si genera la lista off-path di analytics/strategy/.
production_roots:
  - scripts.run_paper
  - scripts.paper_report
  - scripts.backfill_1m_ibkr_paper
  - scripts.run_bl726_prereg_qualification
  - analytics.strategy.lane_b_adapter
  - analytics.qualification.lane_b
  # I sei root della spec §1.4 non bastano: misurato, `analytics.qualification`
  # è un package dentro il confine e `walkforward` importa
  # `analytics.strategy.signals`. Con i soli sei root, `signals` risultava
  # off-path mentre un modulo *dentro* lo usava — cioè un arco dentro->fuori
  # legittimo, che il Contratto A avrebbe bocciato. I root si estendono al
  # package di qualifica intero, che è produzione per definizione.
  - analytics.qualification
  - analytics.qualification.discovery
  - analytics.qualification.dsr
  - analytics.qualification.evaluator
  - analytics.qualification.execution
  - analytics.qualification.intelligence
  - analytics.qualification.models
  - analytics.qualification.periods
  - analytics.qualification.report
  - analytics.qualification.statistics
  - analytics.qualification.walkforward
```

- [ ] **Step 4: Generate the snapshot**

```bash
uv run python scripts/measure/boundary.py --snapshot
```

Expected (misurato al commit `f3d5edd`, e riprodotto durante la stesura di questo piano):

```
confine produzione/laboratorio
  dentro     328 moduli    48207 LOC
  fuori      454 moduli    97195 LOC
  off-path analytics/strategy: 35 moduli
  ARCHI DENTRO -> FUORI: 7
    agents.genetic.adapter -> genetics.genome.signal
    agents.genetic.adapter -> genetics.genome.parameters
    agents.genetic.strategist -> genetics.engine
    agents.genetic.strategist -> genetics.genome.signal
    apps.cli.paper_commands -> analytics.strategy.edge_ensemble_v2
    apps.cli.paper_commands -> scripts.run_g6_wp2_100_sessions
    apps.cli.paper_commands -> scripts.run_g6_wp2_paper_sessions
```

**I 7 archi sono il lavoro di Task 3-4.** Se il numero è diverso da 7, il repo è cambiato dopo `f3d5edd`: leggere la lista, e trattare ogni arco nuovo come un arco da chiudere, non come un numero da aggiornare.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/unit/test_boundary_manifest.py -q`
Expected: PASS — 8 test.

Run: `uv run python scripts/measure/boundary.py --check`
Expected: `confine invariato`, exit 0.

- [ ] **Step 6: Commit**

```bash
git add config/boundary.yaml config/boundary.snapshot.json tests/unit/test_boundary_manifest.py
git commit -m "feat(P2): il confine dichiarato in config/boundary.yaml

Il confine e' un file, non una convenzione: inside_packages, outside_dirs,
production_roots. La lista off-path di analytics/strategy/ si genera da quei
root (35 moduli, 9850 LOC misurati), e lo snapshot committato la rende
visibile in review: quando un modulo entra o esce dal confine, il diff lo
dice.

Deviazione dichiarata da spec §1.4: application/ sta DENTRO. execution lo
importa, execution e' dentro, quindi tenerlo fuori violerebbe il Contratto A
per costruzione.

I production_roots includono il package analytics.qualification intero: con i
soli sei root della spec, analytics.strategy.signals risultava off-path mentre
walkforward - che e' dentro - lo usava."
```

---

## Task 3: split del CLI — `oracle` e `oracle-lab`

**Perché:** `apps/cli/main.py` è il composition root e come tale può importare qualsiasi cosa. Finché è una radice sola, «produzione» non è un insieme: è tutto ciò che il CLI tocca, cioè 143 moduli / 19.888 LOC. Il criterio di ammissione a `oracle` è **meccanico**, non una preferenza: un comando sta in `oracle` se la sua closure AST resta dentro il confine; altrimenti sta in `oracle-lab`.

**Files:**
- Create: `apps/cli/lab.py`
- Modify: `apps/cli/main.py`
- Modify: `config/boundary.yaml` (`outside_modules`)
- Modify: `pyproject.toml` (`[project.scripts]`)
- Test: `tests/unit/test_cli_split.py` (crea)

**Interfaces:**
- Consumes: `load_rule`, `load_modules`, `import_graph`, `closure` (Task 1-2).
- Produces: entrypoint `oracle = apps.cli.main:main` (config, plugins, nats, trade) e `oracle-lab = apps.cli.lab:main` (backtest, agent, paper); `outside_modules` valorizzato con `apps.cli.lab`, `apps.cli.agent_commands`, `apps.cli.paper_commands`.

- [ ] **Step 1: Write the failing test**

Creare `tests/unit/test_cli_split.py`:

```python
"""Split del CLI: `oracle` è produzione, `oracle-lab` è laboratorio (spec §2.1).

Il criterio è meccanico e non negoziabile a occhio: un comando sta in `oracle`
se la closure AST del suo entrypoint resta dentro il confine dichiarato in
config/boundary.yaml. Non è una preferenza estetica — è la stessa regola che
il Contratto A applica ai moduli.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from scripts.measure.boundary import REPO_ROOT, closure, import_graph, load_modules, load_rule

PYPROJECT = REPO_ROOT / "pyproject.toml"


def _graph():  # type: ignore[no-untyped-def]
    mods = load_modules(REPO_ROOT)
    return mods, import_graph(mods, REPO_ROOT)


def test_oracle_entrypoint_stays_inside_the_boundary() -> None:
    rule = load_rule()
    mods, graph = _graph()
    inside, outside = rule.classify(mods, graph)
    reached, missing = closure(graph, ("apps.cli.main",), mods)
    assert missing == []
    leaked = sorted(reached & set(outside))
    assert leaked == [], (
        "`oracle` raggiunge moduli fuori dal confine: "
        f"{leaked} — spostare quei comandi in oracle-lab"
    )


def test_oracle_lab_entrypoint_exists_and_is_declared_outside() -> None:
    rule = load_rule()
    assert "apps.cli.lab" in rule.outside_modules
    assert (REPO_ROOT / "apps/cli/lab.py").exists()


def test_both_entrypoints_are_declared_in_pyproject() -> None:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    scripts = data["project"]["scripts"]
    assert scripts["oracle"] == "apps.cli.main:main"
    assert scripts["oracle-lab"] == "apps.cli.lab:main"


def test_production_entrypoint_does_not_import_the_lab() -> None:
    """`oracle` non può nemmeno conoscere `oracle-lab`: sono due binari."""
    body = (REPO_ROOT / "apps/cli/main.py").read_text(encoding="utf-8")
    for forbidden in ("apps.cli.lab", "apps.cli.agent_commands", "apps.cli.paper_commands"):
        assert forbidden not in body, f"apps/cli/main.py referenzia {forbidden}"


def _registers(body: str, command: str) -> bool:
    """True se *body* registra il subparser *command*.

    `re` e non una sottostringa: `add_parser` è chiamato su una riga per
    `config`/`plugins`/`nats`/`trade` e su due per `agent`/`paper`, quindi
    `f'add_parser("{command}"' in body` darebbe un falso negativo proprio
    sui comandi di laboratorio — cioè il test passerebbe senza che lo split
    sia avvenuto.
    """
    return re.search(rf'add_parser\(\s*"{re.escape(command)}"', body) is not None


def test_lab_entrypoint_carries_the_lab_commands() -> None:
    """I tre comandi di laboratorio sono in lab.py, e i loro parser ci sono."""
    body = (REPO_ROOT / "apps/cli/lab.py").read_text(encoding="utf-8")
    for command in ("backtest", "agent", "paper"):
        assert _registers(body, command), f"lab.py non registra il comando {command}"


def test_production_entrypoint_keeps_the_production_commands() -> None:
    body = (REPO_ROOT / "apps/cli/main.py").read_text(encoding="utf-8")
    for command in ("config", "plugins", "nats", "trade"):
        assert _registers(body, command), f"main.py non registra il comando {command}"
    for command in ("backtest", "agent", "paper"):
        assert not _registers(body, command), (
            f"main.py registra ancora il comando di laboratorio {command}"
        )


def test_both_entrypoints_install_a_mode_guard() -> None:
    """Il mode guard resta su entrambi: anche il laboratorio non parte in LIVE."""
    for rel in ("apps/cli/main.py", "apps/cli/lab.py"):
        body = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "from core.domain.guard import" in body, f"{rel} non istanzia il mode guard"
        assert "guard(" in body, f"{rel} importa il guard ma non lo chiama"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_cli_split.py -q`
Expected: FAIL — `test_oracle_entrypoint_stays_inside_the_boundary` riporta `apps.cli.paper_commands` (e i suoi bersagli) fra i moduli raggiunti fuori dal confine; `test_oracle_lab_entrypoint_exists_and_is_declared_outside` fallisce perché `apps/cli/lab.py` non esiste.

- [ ] **Step 3: Create `apps/cli/lab.py`**

`apps/cli/lab.py` nasce come **copia** di `apps/cli/main.py`, poi si pota. La copia è deliberata: il codice di argparse è fragile e riscritto a mano perde pezzi (un `choices=[...]`, un `dest`, un `default`). Procedura esatta:

1. `git mv apps/cli/main.py apps/cli/lab.py` — no: entrambi devono esistere. Copiare il file e poi lavorare sui due.
2. In `apps/cli/lab.py`: cambiare il docstring di modulo in `"""Oracle Lab CLI — entrypoint di laboratorio."""` e il `prog=` di `ArgumentParser` in `"oracle-lab"`.
3. In `apps/cli/lab.py`: **rimuovere** i subparser `config`, `plugins`, `nats`, `trade` e i loro handler (`_handle_config`, `_handle_plugins`, `_handle_nats`, `_handle_trade_submit`, `_handle_trade_list`, `_handle_trade_cancel`, `_handle_trade_status`, `_handle_trade_kill`, `_handle_trade_reconcile`) e i rami `elif args.command == ...` corrispondenti.
4. In `apps/cli/main.py`: **rimuovere** i subparser `backtest`, `agent`, `paper`, gli handler `_handle_backtest`, `_handle_backtest_run`, `_handle_backtest_list`, `_handle_backtest_compare`, `_handle_agent_run`, `_handle_agent_debate`, `_handle_agent_status`, i rami `elif args.command == ...` corrispondenti e i tre helper `_synthetic_ohlcv`, `_n_dates`, `_parse_date` (usati **solo** dai handler di backtest: verificato, `grep -n '_parse_date\|_synthetic_ohlcv\|_n_dates' apps/cli/main.py` dà usi solo alle righe 392-405, dentro `_handle_backtest_run`).
5. In `apps/cli/lab.py` il ramo `paper` mantiene la sua import pigra di `apps.cli.paper_commands`; il resto è invariato.
6. Verificare che non restino import orfani: `uv run ruff check apps/cli/` (F401) e `uv run mypy apps/cli/` (il `TYPE_CHECKING` di `pl`/`datetime` si sposta con gli helper che lo usano).

- [ ] **Step 4: Declare the lab modules outside the boundary**

In `config/boundary.yaml`, sostituire `outside_modules: []` con:

```yaml
# Moduli esplicitamente fuori, quando il package che li contiene è dentro.
# `apps` è il composition root ed è dentro; ma il CLI di laboratorio non lo è:
# lo dice il criterio di ammissione, non una preferenza. `oracle-lab` è la
# radice di tutto ciò che un modulo di produzione non deve poter raggiungere.
outside_modules:
  - apps.cli.lab
  - apps.cli.agent_commands
  - apps.cli.paper_commands
```

- [ ] **Step 5: Declare the second entrypoint**

In `pyproject.toml`, sostituire la sezione `[project.scripts]`:

```toml
[project.scripts]
oracle = "apps.cli.main:main"
oracle-lab = "apps.cli.lab:main"
```

- [ ] **Step 6: Run the tests and regenerate the snapshot**

Run: `uv run pytest tests/unit/test_cli_split.py -q`
Expected: PASS — 7 test.

Run: `uv run python scripts/measure/boundary.py --snapshot`
Expected: gli archi scendono da **7 a 4** (restano i quattro di `agents.genetic`).

Run: `uv run pytest tests/unit/test_measure_boundary.py tests/unit/test_boundary_manifest.py tests/unit/test_cli_split.py -q`
Expected: PASS.

- [ ] **Step 7: Verify both CLIs still respond**

```bash
uv run python -m apps.cli.main --version
uv run python -m apps.cli.lab --version
uv run python -m apps.cli.main trade --help
uv run python -m apps.cli.lab agent --help
```

Expected: quattro exit 0. `oracle` non conosce `backtest`/`agent`/`paper`; `oracle-lab` non conosce `trade`.

- [ ] **Step 8: Commit**

```bash
git add apps/cli/lab.py apps/cli/main.py pyproject.toml config/boundary.yaml config/boundary.snapshot.json tests/unit/test_cli_split.py
git commit -m "feat(P2): split del CLI in oracle e oracle-lab

apps/cli/main.py era il composition root e come tale poteva importare
qualsiasi cosa: come radice sola, 'produzione' erano 143 moduli / 19888 LOC,
cioe' tutto. Il criterio di ammissione e' meccanico: un comando sta in
`oracle` se la closure AST del suo entrypoint resta dentro il confine.

oracle: config, plugins, nats, trade (24 moduli nella closure di trade).
oracle-lab: backtest, agent, paper — paper_commands raggiunge
scripts.run_g6_wp2_* e analytics.strategy.edge_ensemble_v2, che sono fuori
dal confine per costruzione.

Gli archi dentro->fuori scendono da 7 a 4."
```

---

## Task 4: `agents/genetic/` è codice di `genetics`

**Perché:** quattro dei sette archi dentro→fuori vengono da un solo posto: `agents/genetic/` (adapter, registry, strategist) importa `genetics.{engine,genome.*}`. Non è un agente che usa la genetica — è l'adattatore della genetica, e vive nel package sbagliato. Misurato: nessun modulo dentro il confine lo importa; gli unici consumatori sono `tests/agents/test_genetic.py` e `agents/genetic/__init__.py`. Poiché Fase 3 archivia `genetics/`, spostarlo lì lo porta con sé nel posto giusto.

**Files:**
- Move: `agents/genetic/{__init__,adapter,registry,strategist}.py` → `genetics/agents/{__init__,adapter,registry,strategist}.py`
- Modify: `tests/agents/test_genetic.py` (import)
- Modify: `config/boundary.yaml` (rimuovere qualunque riferimento, se Task 3 non l'ha già coperto)
- Test: `tests/unit/test_boundary_closure.py` (crea — è il test che questo task fa passare)

**Interfaces:**
- Consumes: `load_rule`, `load_modules`, `import_graph` (Task 1-2).
- Produces: `genetics.agents.adapter.GAAdapter`, `genetics.agents.adapter.StrategySuggestion`, `genetics.agents.registry.GARegistryReader`, `genetics.agents.strategist.GeneticStrategist` — stessi nomi di prima, package diverso.

- [ ] **Step 1: Confirm nothing inside the boundary imports it**

```bash
grep -rn "agents.genetic" --include='*.py' core market execution policy analytics agents apps alerting application
```

Expected: **nessun risultato.** Se compare un risultato, fermarsi: quel consumatore va spostato insieme al modulo, oppure `agents/genetic` non è codice di laboratorio e il task va ripensato.

- [ ] **Step 2: Move the files**

```bash
mkdir -p genetics/agents
git mv agents/genetic/__init__.py genetics/agents/__init__.py
git mv agents/genetic/adapter.py genetics/agents/adapter.py
git mv agents/genetic/registry.py genetics/agents/registry.py
git mv agents/genetic/strategist.py genetics/agents/strategist.py
rmdir agents/genetic
```

Poi riscrivere i riferimenti interni nei quattro file: `from agents.genetic.adapter import ...` → `from genetics.agents.adapter import ...` in `__init__.py` e in `strategist.py` (il `TYPE_CHECKING` import).

- [ ] **Step 3: Update the test import**

In `tests/agents/test_genetic.py`, sostituire:

```python
from agents.genetic.adapter import GAAdapter, StrategySuggestion
from agents.genetic.registry import GARegistryReader
from agents.genetic.strategist import GeneticStrategist
```

con:

```python
from genetics.agents.adapter import GAAdapter, StrategySuggestion
from genetics.agents.registry import GARegistryReader
from genetics.agents.strategist import GeneticStrategist
```

E aggiornare il docstring di modulo (`"""Tests for agents/genetic — GeneticStrategist, GAAdapter, GARegistryReader."""` → `"""Tests for genetics/agents — GeneticStrategist, GAAdapter, GARegistryReader."""`).

- [ ] **Step 4: Write the Contract A test**

Creare `tests/unit/test_boundary_closure.py`:

```python
"""Contratto A — chiusura del confine (spec §2.1).

Nessun modulo dell'insieme «dentro» può importare un modulo dell'insieme
«fuori». È il contratto che fa del confine un insieme e non un'etichetta.

Il test **non elenca gli archi**: li calcola dalla regola. Se un arco nuovo
compare, il test dice quale — e la via d'uscita è spostare il modulo o
dichiararlo fuori, mai aggiungere un'eccezione qui.
"""

from __future__ import annotations

import json

import pytest

from scripts.measure.boundary import REPO_ROOT, SNAPSHOT_PATH, import_graph, load_modules, load_rule


@pytest.fixture(scope="module")
def crossings() -> tuple[tuple[str, str], ...]:
    rule = load_rule()
    mods = load_modules(REPO_ROOT)
    graph = import_graph(mods, REPO_ROOT)
    return rule.crossings(mods, graph)


def test_the_boundary_is_closed(crossings: tuple[tuple[str, str], ...]) -> None:
    if crossings:
        rendered = "\n  ".join(f"{src} -> {dst}" for src, dst in crossings)
        pytest.fail(
            f"{len(crossings)} importazioni attraversano il confine "
            f"(spec §2.1, Contratto A):\n  {rendered}\n"
            "Spostare il modulo fuori, o dichiararlo in config/boundary.yaml."
        )


def test_the_snapshot_records_zero_crossings() -> None:
    committed = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    assert committed["crossings"] == [], (
        "lo snapshot registra archi aperti: rigenerarlo dopo averli chiusi"
    )


def test_agents_does_not_reach_genetics(crossings: tuple[tuple[str, str], ...]) -> None:
    """Regressione mirata: `agents/genetic` viveva nel package sbagliato."""
    offenders = [
        src for src, dst in crossings if src.startswith("agents.") and dst.startswith("genetics")
    ]
    assert offenders == []


def test_the_lab_cli_is_the_only_apps_module_outside(
    crossings: tuple[tuple[str, str], ...],
) -> None:
    """`apps` è il composition root: se attraversa il confine, è il lab."""
    offenders = [
        f"{src} -> {dst}"
        for src, dst in crossings
        if src.startswith("apps.") and ".lab" not in src and ".paper_commands" not in src
    ]
    assert offenders == []
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run python scripts/measure/boundary.py --snapshot`
Expected: `ARCHI DENTRO -> FUORI: 0 (confine chiuso)`.

Run: `uv run pytest tests/unit/test_boundary_closure.py tests/agents/test_genetic.py -q`
Expected: PASS.

Run: `uv run pytest tests/agents/ tests/unit/test_boundary_closure.py -q`
Expected: PASS — nessuna regressione nel package agents.

- [ ] **Step 6: Commit**

```bash
git add genetics/agents agents/genetic tests/agents/test_genetic.py tests/unit/test_boundary_closure.py config/boundary.snapshot.json
git commit -m "refactor(P2): agents/genetic -> genetics/agents

Non era un agente che usa la genetica: era l'adattatore della genetica, nel
package sbagliato. Quattro dei sette archi dentro->fuori venivano da qui.
Nessun modulo dentro il confine lo importava - solo i suoi test.

Il confine e' ora chiuso: zero archi dentro->fuori, e il Contratto A ha un
test che li calcola invece di elencarli."
```

---

## Task 5: Contratto A in CI — chiusura del confine

**Perché:** il test AST di Task 4 è un guardrail, non un contratto: gira nel job `test`, non nel job `architecture`, e non copre i package fuori dal confine dichiarato in `config/boundary.yaml` ma dentro `root_packages` di import-linter. Questo task mette la regola grossolana dove import-linter la fa rispettare a monte, e lascia al test la regola fine generata.

**Files:**
- Modify: `pyproject.toml` (`[tool.importlinter]` + un contratto nuovo)
- Modify: `Makefile` (target `contracts` e `boundary`)
- Test: `tests/unit/test_boundary_closure.py` (aggiunge un test sul contratto dichiarato)

**Interfaces:**
- Consumes: `config/boundary.yaml` (Task 2), `BoundaryRule` (Task 1).
- Produces: target `make contracts` (esegue `lint-imports`) e `make boundary` (esegue `boundary.py --check`).

- [ ] **Step 1: Write the failing test**

Aggiungere in coda a `tests/unit/test_boundary_closure.py`:

```python
def test_importlinter_declares_the_boundary_contract() -> None:
    """La regola grossolana sta in CI, non solo in un test.

    `lint-imports` gira nel job `architecture` di ci.yml, bloccante. Il test
    AST copre la regola fine (moduli generati); questo contratto copre i
    package, e vale anche per chi non esegue pytest.
    """
    import tomllib

    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = data["tool"]["importlinter"]["contracts"]
    boundary = [
        c for c in contracts if c.get("name") == "boundary: production does not import the lab"
    ]
    assert len(boundary) == 1, "manca il contratto `boundary: production does not import the lab`"
    contract = boundary[0]
    assert contract["type"] == "forbidden"
    assert set(contract["source_modules"]) >= {
        "core",
        "market",
        "execution",
        "policy",
        "analytics",
        "agents",
        "apps",
        "alerting",
    }
    assert contract["forbidden_modules"] == ["genetics"]


def test_importlinter_roots_cover_every_inside_package() -> None:
    """Un package dentro il confine ma fuori da root_packages non è protetto."""
    import tomllib

    from scripts.measure.boundary import load_rule

    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    roots = set(data["tool"]["importlinter"]["root_packages"])
    inside = set(load_rule().inside_packages)
    assert inside <= roots, (
        f"package dentro il confine ma fuori da root_packages: {sorted(inside - roots)}"
    )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_boundary_closure.py -q -k importlinter`
Expected: FAIL — `AssertionError: manca il contratto 'boundary: production does not import the lab'`.

- [ ] **Step 3: Add the contract**

In `pyproject.toml`, aggiungere `alerting` e `application` a `root_packages` (sono già entrambi dentro il confine dichiarato; `application` c'è già, `alerting` no). Poi, in coda alla sezione contratti:

```toml
# ─ Contratto A — chiusura del confine (spec §2.1) ─────────────────────
# Il confine produzione/laboratorio è dichiarato in config/boundary.yaml.
# Qui sta la regola grossolana a livello di package; la regola fine (i 35
# moduli off-path generati di analytics/strategy/) sta in
# tests/unit/test_boundary_closure.py, perché dipende da una lista che si
# genera e non si scrive.
#
# `forbidden_modules` contiene solo `genetics`: gli altri insiemi fuori dal
# confine (`scripts`, `experiments`, `plugins`, `orchestration`, `research`,
# `probe`, `models`) non sono package importabili con questi nomi, e i moduli
# off-path di analytics/strategy/ non sono esprimibili a livello di package.
# Il test AST li copre tutti.
[[tool.importlinter.contracts]]
name = "boundary: production does not import the lab"
type = "forbidden"
source_modules = [
    "core",
    "application",
    "market",
    "execution",
    "policy",
    "analytics",
    "agents",
    "alerting",
    "apps",
]
forbidden_modules = [
    "genetics",
]
```

- [ ] **Step 4: Run the contract**

Run: `uv run lint-imports`
Expected: verde, con la nuova riga `boundary: production does not import the lab KEPT` fra i contratti. Se è `BROKEN`, la lista dei moduli offesi è l'elenco esatto degli archi da chiudere — e sono quelli di Task 3-4.

- [ ] **Step 5: Add the Makefile targets**

In `Makefile`, aggiungere in testa alla lista `.PHONY`, e in coda al file:

```make
# Architettura: i due contratti (spec §2.1) e la misura del confine.
contracts:
	uv run --frozen lint-imports

boundary:
	uv run --frozen python scripts/measure/boundary.py --check
```

E allineare `typecheck` ai package che esistono davvero — oggi elenca `research/` e `audit/`, che sono shell vuote destinate a sparire in Task 9:

```make
typecheck:
	uv run --frozen mypy core/ market/ analytics/ execution/ genetics/ agents/ policy/ application/ alerting/ apps/ scripts/measure/
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_boundary_closure.py -q`
Expected: PASS — 6 test.

Run: `make contracts && make boundary`
Expected: entrambi exit 0.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml Makefile tests/unit/test_boundary_closure.py
git commit -m "feat(P2): Contratto A in CI - il confine e' un insieme, non un'etichetta

Il contratto import-linter copre la regola grossolana a livello di package
nel job `architecture` di CI, bloccante; il test AST copre la regola fine sui
35 moduli off-path generati. root_packages ora include alerting, che era
dentro il confine dichiarato ma fuori dalla giurisdizione di import-linter.

Target make contracts e make boundary. typecheck allineato ai package reali:
research/ e audit/ erano shell vuote nello scope di mypy strict."
```

---

## Task 6: Contratto B — il percorso ordini

**Perché:** il Contratto A dice cosa non può entrare nel confine. Il Contratto B dice cosa non può entrare **nel percorso che muove i soldi**: mode guard → risk kernel → OMS → broker. È l'unico contratto che non si allarga mai per comodità, perché è quello che protegge i soldi. Misurato oggi: `core/`, `execution/` e `policy/` non importano già niente da `agents`, `apps`, `analytics`, `genetics` — quindi il contratto passa subito e serve da regressione. Manca una cosa perché l'insieme sia un *enclosure* e non una direzione sola: `analytics/strategy/lane_b_adapter.py:72` importa `execution.paper_orchestrator.OrderIntent`, cioè la ricerca punta dentro il percorso ordini. La dipendenza si toglie spostando il tipo dove appartiene: `application/contracts`.

**Files:**
- Modify: `application/contracts/__init__.py` (ospita `OrderIntent`)
- Modify: `execution/paper_orchestrator.py` (ri-esporta da `application.contracts`)
- Modify: `analytics/strategy/lane_b_adapter.py` (importa il contratto, non execution)
- Modify: `tests/unit/test_architecture_boundaries.py` (ALLOWED di `analytics`)
- Modify: `pyproject.toml` (contratto B)
- Test: `tests/unit/test_order_path_contract.py` (crea)

**Interfaces:**
- Consumes: `application.contracts` (esistente), `execution.paper_orchestrator.OrderIntent` (esistente).
- Produces: `application.contracts.OrderIntent` — dataclass congelata con i campi `instrument_id: str`, `side: str`, `quantity: Decimal`, `backtest_price: Decimal`, `strategy: str = ""`, `meta: dict[str, Any] = field(default_factory=dict)`; `execution.paper_orchestrator.OrderIntent` resta un alias dello stesso oggetto (identità, non copia).

- [ ] **Step 1: Write the failing test**

Creare `tests/unit/test_order_path_contract.py`:

```python
"""Contratto B — il percorso ordini (spec §2.1).

mode guard -> risk kernel -> OMS -> broker. Questi moduli muovono soldi e
devono poter essere ragionati in isolamento: non importano il piano
intelligence (agents/apps) né la ricerca (analytics/genetics).

L'insieme non è una lista scritta a mano: si scopre da glob, così un modulo
nuovo in execution/brokers/ entra automaticamente. Se un giorno servisse un
tipo condiviso, il posto è application/contracts — come OrderIntent — non
un'eccezione qui.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Il percorso ordini, scoperto per glob: nessuna lista da tenere aggiornata.
ORDER_PATH_GLOBS = (
    "core/oms*.py",
    "core/ledger*.py",
    "core/reconciliation*.py",
    "core/recovery.py",
    "core/kill.py",
    "core/auth.py",
    "core/domain/guard.py",
    "execution/order_manager/*.py",
    "execution/brokers/*.py",
    "execution/paper_orchestrator.py",
    "execution/runner.py",
    "execution/session_guards.py",
    "policy/prop_firm/governor.py",
    "policy/prop_firm/order_risk.py",
)

#: Vietati sul percorso ordini. `analytics` è vietato in blocco: se serve un
#: contratto di segnale, il posto è application/contracts.
FORBIDDEN = frozenset({"agents", "apps", "analytics", "genetics"})


def _order_path() -> list[Path]:
    paths: list[Path] = []
    for pattern in ORDER_PATH_GLOBS:
        paths.extend(REPO_ROOT.glob(pattern))
    unique = sorted({p for p in paths if p.is_file() and "__pycache__" not in p.parts})
    assert unique, "il glob del percorso ordini non trova niente: i path sono cambiati"
    return unique


def _first_party_tops(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    tops: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            tops.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module is None or node.level > 0:
                continue
            tops.add(node.module.split(".")[0])
    return tops


@pytest.mark.parametrize("path", _order_path(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_order_path_imports_no_intelligence_plane(path: Path) -> None:
    violations = _first_party_tops(path) & FORBIDDEN
    assert not violations, (
        f"{path.relative_to(REPO_ROOT)} importa {sorted(violations)}: il percorso ordini "
        "non importa il piano intelligence ne' la ricerca (spec §2.1, Contratto B)"
    )


def test_order_path_covers_every_broker() -> None:
    """Se nasce un broker nuovo, deve essere coperto dal contratto."""
    brokers = {p.name for p in (REPO_ROOT / "execution/brokers").glob("*.py")}
    covered = {p.name for p in _order_path() if p.parent.name == "brokers"}
    assert brokers <= covered, f"broker non coperti dal contratto: {sorted(brokers - covered)}"


def test_order_intent_is_a_shared_contract() -> None:
    """`OrderIntent` è un contratto condiviso, non un tipo di execution."""
    from application.contracts import OrderIntent as ContractIntent
    from execution.paper_orchestrator import OrderIntent as Reexported

    assert ContractIntent is Reexported, (
        "execution.paper_orchestrator deve ri-esportare lo stesso oggetto da "
        "application.contracts: due definizioni divergono al primo edit"
    )


def test_lane_b_adapter_does_not_import_execution() -> None:
    """L'adapter Lane B parla contratti, non execution (spec §2.1)."""
    tops = _first_party_tops(REPO_ROOT / "analytics/strategy/lane_b_adapter.py")
    assert "execution" not in tops, (
        "la parity-port exception e' ancora aperta: analytics.strategy.lane_b_adapter "
        "importa execution; il tipo condiviso va in application.contracts"
    )


def test_importlinter_declares_the_order_path_contract() -> None:
    import tomllib

    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = data["tool"]["importlinter"]["contracts"]
    found = [
        c
        for c in contracts
        if c.get("name") == "order path imports no intelligence or research plane"
    ]
    assert len(found) == 1, (
        "manca il contratto `order path imports no intelligence or research plane`"
    )
    assert found[0]["type"] == "forbidden"
    assert set(found[0]["source_modules"]) == {"core", "execution", "policy"}
    assert set(found[0]["forbidden_modules"]) == {"agents", "apps", "analytics", "genetics"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_order_path_contract.py -q`

Expected: FAIL su tre fronti —
- `test_order_intent_is_a_shared_contract`: `ImportError: cannot import name 'OrderIntent' from 'application.contracts'`;
- `test_lane_b_adapter_does_not_import_execution`: l'adapter importa `execution`;
- `test_importlinter_declares_the_order_path_contract`: contratto assente.

I test parametrizzati sul percorso ordini passano già: è il punto di partenza misurato, e servono da regressione.

- [ ] **Step 3: Put `OrderIntent` in `application/contracts`**

In `application/contracts/__init__.py`, aggiungere il tipo. La definizione si copia **verbatim** da `execution/paper_orchestrator.py:55-81` — verificato: è `@dataclass(frozen=True)`, quindi resta congelata — e si aggiungono gli import `from dataclasses import dataclass, field`, `from decimal import Decimal`, `from typing import Any`.

```python
@dataclass(frozen=True)
class OrderIntent:
    """Un intento d'ordine emesso da un segnale.

    Contratto condiviso fra chi genera il segnale (`analytics`) e chi lo
    esegue (`execution`): vive qui perché è l'unico posto che entrambi
    possono importare senza che uno dei due dipenda dall'altro. Il
    docstring del package lo dice già: «shared between the intelligence
    plane (agents) and the safety control plane (execution)».

    Dataclass congelata e non modello pydantic come gli altri contratti
    di questo package: è costruita dentro il ciclo interno del backtest
    e la sua identità è asserita da `test_order_intent_is_a_shared_contract`.
    La validazione pydantic su un DTO di percorso caldo è costo senza
    beneficio, e cambierebbe la semantica di uguaglianza su cui
    `execution/runner.py` si appoggia.

    Attributes
    ----------
    instrument_id : str
        Ticker / contract id (e.g. "SPY", "ES=1FUT").
    side : str
        "buy" | "sell".
    quantity : Decimal
        Number of shares / contracts.
    backtest_price : Decimal
        The entry price assumed by the backtest when this signal was
        generated.  Used as the reference for slippage computation.
    strategy : str
        Strategy name (e.g. "lane_b_composite", "lane_d_vrp").
    meta : dict
        Free-form metadata (signal_score, screen_date, etc).
    """

    instrument_id: str
    side: str
    quantity: Decimal
    backtest_price: Decimal
    strategy: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
```

Aggiungere `OrderIntent` a `__all__`.

**Conseguenza misurata:** questo package importa `pydantic` a livello di modulo (i contratti esistenti sono `BaseModel`), quindi `execution.paper_orchestrator` — che oggi è stdlib-only — acquisisce quella dipendenza nel proprio percorso di import. Verificarlo, non assumerlo:

```bash
uv run python -c "import execution.paper_orchestrator as m; print(m.OrderIntent)"
```

Se il comando fallisce o se la dipendenza risulta inaccettabile, il ripiego è `core/domain/order.py` — `core` è il kernel, entrambi i lati possono importarlo (`ALLOWED["analytics"]` include `core`, `ALLOWED["execution"] = {"core", "application"}`), e non tira pydantic. **Non** creare `application/contracts/order.py`: non aiuterebbe, perché l'`__init__` del package viene eseguito comunque.

- [ ] **Step 4: Re-export it from `execution.paper_orchestrator`**

In `execution/paper_orchestrator.py`, sostituire la **definizione** della dataclass `OrderIntent` con una ri-esportazione dello stesso oggetto:

```python
from application.contracts import OrderIntent

__all__ = [
    "OrderIntent",
    "PaperOrchestrator",
    "SlippageLedger",
    # ... gli altri nomi già presenti in __all__
]
```

Nessun consumatore cambia: `execution/runner.py:67` e `analytics/strategy/lane_b_adapter.py` continuano a importare `OrderIntent` dal posto di prima, ma ottengono lo stesso oggetto. `test_order_intent_is_a_shared_contract` asserisce l'identità (`is`), non l'uguaglianza: due dataclass con gli stessi campi sono due tipi diversi, e il primo edit li fa divergere.

- [ ] **Step 5: Point the adapter at the contract**

In `analytics/strategy/lane_b_adapter.py`:

- riga 72: `from execution.paper_orchestrator import OrderIntent` → `from application.contracts import OrderIntent`
- aggiornare il paragrafo `Architectural placement` del docstring di modulo (righe 10-19), che oggi argomenta l'opposto: sostituirlo con

```
Architectural placement
-----------------------
The adapter lives in ``analytics/strategy/`` because its primary input is
the pre-registered fundamental composite score from
:mod:`analytics.strategy.catalog.value`.  The type it emits —
:class:`~application.contracts.OrderIntent` — is a shared contract, not an
``execution`` type: it lives in :mod:`application.contracts` so that
``analytics`` and ``execution`` can both speak it without either depending
on the other.  The former ``execution.paper_orchestrator`` import was the
parity-port exception tracked by ``tests/unit/test_architecture_boundaries.py``;
it is closed here.
```

- aggiornare i riferimenti nel resto del docstring (`:class:`~execution.paper_orchestrator.PaperOrchestrator`` resta: l'orchestratore è execution, e il docstring può nominarlo senza importarlo).

- [ ] **Step 6: Widen the layer model for `analytics`**

In `tests/unit/test_architecture_boundaries.py`, la riga

```python
    "analytics": {
        "core",
        "market",
        "policy",
        "genetics",
        # TODO(P2): qualification parity port + MetaApi provider relocation
        "execution",
    },
```

diventa

```python
    "analytics": {
        "core",
        "application",  # shared contracts (OrderIntent) — P2
        "market",
        "policy",
        "genetics",
        # TODO(P2-residuo): qualification parity port + MetaApi provider
        # relocation.  Non più "parity port": l'adapter Lane B parla
        # application.contracts.
        "execution",
    },
```

**Non** rimuovere `execution` dalla lista euristicamente: rimuoverla *dopo* aver verificato che il test passa senza. Se fallisce, l'import residuo è un secondo punto di accoppiamento che questo task non aveva previsto — annotarlo e lasciare `execution` con un TODO aggiornato, invece di allargare il task.

Run: `uv run pytest tests/unit/test_architecture_boundaries.py -q`

- [ ] **Step 7: Add Contract B to import-linter**

In `pyproject.toml`, in coda alla sezione contratti:

```toml
# ── Contratto B — percorso ordini (spec §2.1) ──────────────────────────
# mode guard -> risk kernel -> OMS -> broker. È l'unico contratto che non si
# allarga mai per comodità, perché è quello che protegge i soldi.
#
# `analytics` è vietato in blocco, senza l'eccezione "salvo i contratti di
# segnale": un contratto di segnale è esattamente ciò che ora vive in
# `application/contracts` (OrderIntent) e può essere importato da entrambe le
# parti. Un'eccezione nominata per package sarebbe la prima crepa.
[[tool.importlinter.contracts]]
name = "order path imports no intelligence or research plane"
type = "forbidden"
source_modules = ["core", "execution", "policy"]
forbidden_modules = ["agents", "apps", "analytics", "genetics"]
```

- [ ] **Step 8: Run tests to verify they pass**

Run: `uv run lint-imports`
Expected: verde, con entrambi i contratti nuovi `KEPT`.

Run: `uv run pytest tests/unit/test_order_path_contract.py tests/unit/test_architecture_boundaries.py -q`
Expected: PASS.

Run: `uv run pytest tests/unit/test_composite_lane_b.py tests/unit/test_lane_b_adapter.py -q`
Expected: PASS — l'adapter non cambia comportamento, cambia solo la provenienza di un tipo.

Run: `uv run pytest tests/ -q -x`
Expected: PASS — 3.681 test verdi.

- [ ] **Step 9: Commit**

```bash
git add application/contracts/__init__.py execution/paper_orchestrator.py analytics/strategy/lane_b_adapter.py pyproject.toml tests/unit/test_architecture_boundaries.py tests/unit/test_order_path_contract.py
git commit -m "feat(P2): Contratto B - il percorso ordini in isolamento

mode guard -> risk kernel -> OMS -> broker non importa il piano intelligence
(agents/apps) ne' la ricerca (analytics/genetics). Misurato: era gia' vero,
quindi il contratto nasce come regressione bloccante - e' l'unico che non si
allarga mai per comodita'.

Chiude la parity-port exception: OrderIntent passa a application.contracts,
il package che entrambe le parti possono importare. execution.paper_orchestrator
lo ri-esporta (stesso oggetto, non una copia) e lane_b_adapter smette di
importare execution. Il percorso ordini e' ora un enclosure, non una
direzione sola."
```

---

## Task 7: igiene documentale

**Perché:** 316 documenti / 13 MB senza un indice sono un archivio, non una biblioteca: non si sa cosa è canonico e cosa è storico, quindi si legge tutto o niente. **Nessun documento viene cancellato** (§2.2): i report sono l'evidenza dei verdetti.

**Files:**
- Create: `docs/INDEX.md`
- Create: `docs/archive/`
- Create: `docs/backlog/{gates,frozen-mutageno,opzione-c,hygiene,edge-factory,renaissance-parity,knowledge-base,data-lake}.md`
- Modify: `BACKLOG.md` (diventa indice)
- Modify: `ROADMAP.md` (potatura §10-11)
- Move: i 28 doc sciolti in `docs/` → `docs/plans/`, `docs/reports/`, `docs/archive/`
- Move: `audit/security-failopen-report.md` → `docs/reviews/`
- Test: `tests/unit/test_backlog_split.py` (crea)

**Interfaces:**
- Consumes: niente di codice.
- Produces: `docs/INDEX.md` (mappa canonico/storico); `BACKLOG.md` come indice verso `docs/backlog/*.md`.

- [ ] **Step 1: Write the failing test**

Creare `tests/unit/test_backlog_split.py`:

```python
"""Lo split del backlog non perde item (spec §3 Fase 1).

Spezzare un monolite di 68 KB a mano è il modo più affidabile di perdere
righe. Il test confronta l'inventario degli ID nel file attuale con quello
nel commit precedente allo split: se differiscono, qualcosa è sparito.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: `- [x] **BL-001** P1 — ...` — la classe di caratteri evita l'alternanza,
#: che la allowlist lean-ctx spezza.
ITEM = re.compile(r"^- \[.\] \*\*(?P<id>[A-Za-z0-9-]+)\*\*", re.MULTILINE)

#: Il commit immediatamente precedente allo split, da fissare quando il
#: task parte (`git rev-parse HEAD~1` al momento del commit di questo task).
BASE_REV = "HEAD~1"


def _inventory(text: str) -> set[str]:
    return {m.group("id") for m in ITEM.finditer(text)}


def _inventory_at(rev: str, rel_path: str) -> set[str]:
    out = subprocess.run(
        ["git", "show", f"{rev}:{rel_path}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return _inventory(out)


def test_no_backlog_item_was_lost() -> None:
    before = _inventory_at(BASE_REV, "BACKLOG.md")
    current: set[str] = set()
    for path in sorted((REPO_ROOT / "docs/backlog").glob("*.md")):
        current |= _inventory(path.read_text(encoding="utf-8"))
    current |= _inventory((REPO_ROOT / "BACKLOG.md").read_text(encoding="utf-8"))
    missing = sorted(before - current)
    added = sorted(current - before)
    assert missing == [], f"item di backlog persi nello split: {missing}"
    assert added == [], f"item inventati nello split: {added}"


def test_backlog_index_points_at_every_area_file() -> None:
    index = (REPO_ROOT / "BACKLOG.md").read_text(encoding="utf-8")
    for path in sorted((REPO_ROOT / "docs/backlog").glob("*.md")):
        assert path.name in index, f"BACKLOG.md non indicizza {path.name}"


def test_archive_dir_exists() -> None:
    assert (REPO_ROOT / "docs/archive").is_dir()


def test_docs_index_exists_and_names_the_canonical_documents() -> None:
    index = (REPO_ROOT / "docs/INDEX.md").read_text(encoding="utf-8")
    for canonical in ("ARCHITECTURE.md", "RUNBOOK.md", "GOVERNANCE.md", "ADR/README.md"):
        assert canonical in index, f"docs/INDEX.md non nomina {canonical}"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_backlog_split.py -q`
Expected: FAIL — `docs/backlog` non esiste.

- [ ] **Step 3: Split `BACKLOG.md`**

Creare `docs/backlog/` con questi file, spostando **intere sezioni** (dalla riga `## X` fino alla `##` successiva), senza riscrivere una riga di contenuto:

| file | sezioni spostate |
|---|---|
| `docs/backlog/gates.md` | `G0 Baseline Veritiera`, `G1 Autorità/ambienti`, `G2 Verità futures e point-in-time`, `G3 Ledger/OMS durevoli`, `G4 Hard risk non bypassabile`, `G5 Research truth`, `S0 Diagnosi e governance`, `G6 Paper & shadow operations`, `Edge Portfolio`, `G6-I Intelligence Feedback Loop`, `G7 Certificazione programma prop-firm`, `Trasversali / cleanup` |
| `docs/backlog/frozen-mutageno.md` | `G10` … `G14`, `ADR backlog` |
| `docs/backlog/opzione-c.md` | `Opzione C — Zero-cost workflow` |
| `docs/backlog/hygiene.md` | `P0 Architecture Hygiene`, `P1 — Verità metrica e runner canonico` |
| `docs/backlog/edge-factory.md` | `Edge Research Factory` |
| `docs/backlog/renaissance-parity.md` | `Sprint Renaissance-parity` |
| `docs/backlog/knowledge-base.md` | `Knowledge Base — 13 domini` |
| `docs/backlog/data-lake.md` | `BL-301 Data Lake` |

In `BACKLOG.md` restano: il titolo, `## Regole` (stati, DoD, priorità), una tabella indice con una riga per file (nome, contenuto, quanti item aperti) e `## Note operative`. In testa a ogni file di area, un rimando a `BACKLOG.md` per le regole.

Verificare con lo Step 4, non a occhio: 216 occorrenze di `BL-` prima, le stesse dopo.

- [ ] **Step 4: Generate and check**

```bash
uv run python scripts/measure/dirloc.py . docs/backlog
wc -c BACKLOG.md docs/backlog/*.md
uv run pytest tests/unit/test_backlog_split.py -q
```

Expected: 216 item totali fra `BACKLOG.md` e `docs/backlog/*.md`, e i test PASS.

- [ ] **Step 5: Prune the ROADMAP**

In `ROADMAP.md`, le sezioni `## 10. Mutageno Gates — G10 → G14` (righe 538-673) e `## 11. Tassonomia Mutageno — Strategie 1–100` (righe 674-825) descrivono 136 righe di un catalogo che §14 ha **congelato**: *«Mutageno G10-G14 (catalogo 100 strategie, meta-optimizer, evolution loop) resta congelato finché la factory non produce ≥ 1 edge APPROVED»*. Sostituirle con una sola sezione:

```markdown
## 10. Mutageno Gates — G10 → G14 (CONGELATI)

Congelati da §14 (2026-08-21): *«Mutageno G10-G14 (catalogo 100 strategie,
meta-optimizer, evolution loop) resta congelato finché la factory non produce
≥ 1 edge APPROVED. Costruire moduli attorno a zero edge è debito»*.

La definizione dei gate e la tassonomia delle 100 strategie sono in
`docs/archive/roadmap-mutageno-g10-g14.md` — non cancellate, spostate.

Stato: **0/5 gate avviati.** L'Edge Research Factory (§14) è il motore che
li sostituisce: il sistema che genera le piste edge non è più il catalogo al
buio.
```

E spostare il testo rimosso in `docs/archive/roadmap-mutageno-g10-g14.md`, con un'intestazione datata.

- [ ] **Step 6: Create `docs/INDEX.md`**

```markdown
# Indice dei documenti

> Cosa è canonico e cosa è storico. Un documento **canonico** è normativo:
> se il codice lo contraddice, il codice è sbagliato. Un documento **storico**
> è evidenza: non si aggiorna, e contraddirlo non è un difetto.

## Canonici

| Documento | Cosa norma |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | la regola di dipendenza fra i layer (§3.1) e la struttura dei package |
| [SPECIFICATION.md](SPECIFICATION.md) | il contratto funzionale del sistema |
| [DOMAIN_MODEL.md](DOMAIN_MODEL.md) | entità, stati, invarianti |
| [GOVERNANCE.md](GOVERNANCE.md) | chi decide cosa, e con quale evidenza |
| [POLICY_ENGINE.md](POLICY_ENGINE.md) | il motore di policy e il risk kernel |
| [SECURITY.md](SECURITY.md) | modello di minaccia e confini di autorità |
| [EVENTS.md](EVENTS.md) | il contratto degli eventi |
| [PLUGIN_API.md](PLUGIN_API.md) | l'API di estensione |
| [RUNBOOK.md](RUNBOOK.md) | come si opera il sistema |
| [ADR/README.md](ADR/README.md) | le decisioni architetturali e la loro relazione |
| [DATA_SOURCES.md](DATA_SOURCES.md) | le fonti dati e i loro gap dichiarati |
| [CREDENTIALS.md](CREDENTIALS.md) | dove vivono le credenziali (non i valori) |
| [../PROJECT.md](../PROJECT.md) | cosa non si fa senza ADR |
| [../ROADMAP.md](../ROADMAP.md) | i gate di capacità e la sequenza |
| [../BACKLOG.md](../BACKLOG.md) | le attività, per area |
| [ORACLE_AUTOPILOT_STATUS.md](ORACLE_AUTOPILOT_STATUS.md) | lo stato corrente, gate per gate |

## Piani e spec di lavoro

`plans/` — i piani in corso e le spec di design. `superpowers/specs/` e
`superpowers/plans/` — i piani di distillazione 2026-09-17.

## Evidenza (storico, non si aggiorna)

`reports/` — i verdetti dei gate con i loro numeri. `reviews/` — le review.
`firm_sources/` — gli snapshot delle regole delle prop-firm con data e URL.
`knowledge-base/` — gli studi per dominio. `archive/` — ciò che è stato
superato: si conserva perché dice da dove si viene.
```

**Attenzione:** l'elenco canonico qui sopra è un **punto di partenza verificato a metà**: prima di scrivere il file, controllare che ogni voce esista (`ls docs/<nome>`) e che il documento dica davvero quello che la tabella gli attribuisce. Se una voce non esiste o non dice quello, correggere la tabella — non creare il documento.

- [ ] **Step 7: Relocate the loose documents**

I 28 file `.md` in `docs/` (esclusi quelli canonici della tabella) vanno in:

- `docs/plans/` — i piani datati (`plan-*.md`, `task-list-prossimi-passi.md`, `free-1m-data-strategy.md`, `integration-blueprint-4-frameworks.md`, `plan-integrazione-*.md`, `plan-production-grade.md`, `plan-profitable-system.md`, `BL-301-data-lake-audit-and-integration-plan.md`);
- `docs/reports/` — le analisi con numeri (`analisi-completa-20260729.md`, `G6-PAPER-ANALYSIS.md`, `G6-SPRINT1-RESULTS.md`, `SWEEP_ROOT_CAUSE_ANALYSIS.md`, `AUDIT_FINDINGS.md`, `research-miracoli.md`, `PROP_FIRM_READINESS_ROADMAP.md`, `IBKR_PAPER_SETUP.md`);
- `docs/archive/` — ciò che è superato e non si aggiorna.

Usare `git mv`, mai `rm`. Dopo ogni spostamento:

```bash
grep -rn "<nome-file>" --include='*.md' --include='*.py' . 2>/dev/null | grep -v '\.venv\|\.omx\|trading-os/'
```

e correggere i rimandi interni rotti. Un documento che punta a un file spostato è peggio di un documento mancante.

- [ ] **Step 8: Move the audit report and verify**

```bash
git mv audit/security-failopen-report.md docs/reviews/security-failopen-report.md
```

- [ ] **Step 9: Run the tests**

Run: `uv run pytest tests/unit/test_backlog_split.py -q`
Expected: PASS — 4 test.

Run: `uv run pytest tests/ -q -x`
Expected: PASS — nessun test legge un documento per path assoluto, ma verificarlo è il punto.

- [ ] **Step 10: Commit**

```bash
git add docs BACKLOG.md ROADMAP.md tests/unit/test_backlog_split.py
git commit -m "docs(P2): indice, backlog per area, roadmap potato

316 documenti senza indice sono un archivio, non una biblioteca. docs/INDEX.md
dice cosa e' canonico (normativo) e cosa e' storico (evidenza).

BACKLOG.md (68 KB) spezzato in 8 file per area con BACKLOG.md come indice:
216 item prima, 216 dopo, e un test che confronta l'inventario con git.
ROADMAP.md potato di §10-11 (136 righe di un catalogo congelato da §14):
spostate in docs/archive/, non cancellate.

Nessun documento cancellato."
```

---

## Task 8: igiene degli script

**Perché:** 118 script `.py` in `scripts/`, di cui 51 `run_*`: la maggior parte sono sprint conclusi che nessuno eseguirà più, e la loro presenza rende impossibile dire quali siano gli entrypoint operativi. La spec §3 Fase 1 dà la regola di ammissione: **uno script o è un entrypoint operativo, o rigenera un artefatto committato.**

**Files:**
- Create: `scripts/archive/` (destinazione)
- Create: `scripts/README.md` (la regola di ammissione, scritta)
- Move: gli script che non passano la regola
- Test: `tests/unit/test_scripts_admission.py` (crea)

**Interfaces:**
- Consumes: niente.
- Produces: `scripts/README.md` con la regola; `ALLOWED = frozenset(...)` nel test, allineato alle voci del README.

- [ ] **Step 1: Write the failing test**

Creare `tests/unit/test_scripts_admission.py`:

```python
"""La regola di ammissione a scripts/ (spec §3 Fase 1).

Uno script o è un entrypoint operativo, o rigenera un artefatto committato.
Tutto il resto vive in scripts/archive/ — spostato, non cancellato.

L'insieme ammesso è dichiarato qui e nel README: sono la stessa lista, e
questo test tiene le due copie allineate. Quando arrivasse uno script nuovo,
il test fallisce e la domanda è una sola: entrypoint o generatore?
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts"

#: Script ammessi direttamente in scripts/: entrypoint operativi + generatori
#: di artefatti committati. Ogni voce è nel README con la sua motivazione.
ALLOWED = frozenset(
    {
        # ── entrypoint operativi (usati da systemd, runbook, CI o procedure)
        "run_paper.py",
        "run_paper_lane_b.py",  # P1 Fase 0d: runtime EOD di Lane B
        "paper_report.py",
        "backfill_1m_ibkr_paper.py",
        "refresh_lake.py",
        "monitor_prop_rules.py",
        "run_bl726_prereg_qualification.py",
        "set_registry_state.py",
        "generate_alert_report.py",
        "register_thesis.py",
        "record_outcome.py",
        "check_dataset_pin.py",
        "lake_status.py",
        "start_ibkr_gateway.sh",
        "run_m31_candidate_sweep.sh",
        "check_credentials.sh",
        "check_env.sh",
        "__init__.py",  # package marker
        # ── generatori di artefatti committati
        "build_edge_factory_registry.py",
        "build_economic_calendar.py",
        "build_macro_calendar.py",
        "build_curated_contracts.py",
        "fetch_firm_snapshots.py",
        "extract_snapshot_text.py",
        "fetch_macro_events.py",
        "ui_extract_design_refs.py",
        # ── misuratori del repo (P2 Task 1)
        "measure",  # directory: scripts/measure/
    }
)

SUBDIRS = frozenset({"archive", "crew", "legacy", "measure", "systemd"})


def test_no_unclassified_script() -> None:
    present = {p.name for p in SCRIPTS.glob("*") if p.is_file()}
    unclassified = sorted(present - ALLOWED)
    assert unclassified == [], (
        "script non classificati: "
        f"{unclassified} — spostarli in scripts/archive/ oppure ammetterli "
        "in ALLOWED e in scripts/README.md, con la motivazione"
    )


def test_every_allowed_name_exists() -> None:
    """Una lista ammessa che nomina file inesistenti è una lista vecchia."""
    missing = sorted(n for n in ALLOWED if n != "measure" and not (SCRIPTS / n).exists())
    assert missing == [], f"ALLOWED nomina file che non esistono: {missing}"


def test_archive_exists_and_is_not_empty() -> None:
    archive = SCRIPTS / "archive"
    assert archive.is_dir()
    assert list(archive.rglob("*.py")), "scripts/archive/ è vuota: lo split non è avvenuto"


def test_readme_declares_the_admission_rule() -> None:
    readme = (SCRIPTS / "README.md").read_text(encoding="utf-8")
    assert "entrypoint operativo" in readme
    assert "artefatto committato" in readme
    assert "archive/" in readme
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_scripts_admission.py -q`
Expected: FAIL — `test_no_unclassified_script` elenca ~100 nomi; `scripts/archive/` non esiste.

- [ ] **Step 3: Write `scripts/README.md`**

```markdown
# scripts/

Due soli motivi per stare qui:

1. **Entrypoint operativo** — lo esegue una procedura: systemd, un runbook in
   `docs/runbooks/`, un cron, o una fase di CI.
2. **Generatore di artefatto committato** — il suo output è un file che vive
   nel repo (un calendario, un registry, uno snapshot di regole, uno
   snapshot del confine). Rigenerabile ⇒ il file committato è verificabile.

Tutto il resto è **storia**: gli script di uno sprint concluso non sono
entrypoint e non rigenerano niente. Vanno in `scripts/archive/`, **spostati e
non cancellati** — un risultato di qualifica si legge meglio con accanto il
codice che l'ha prodotto.

## La lista ammessa

`tests/unit/test_scripts_admission.py` tiene la lista, e questo README la
spiega. Sono la stessa lista: aggiungere uno script significa toccare
entrambi, e il test fallisce finché non l'hai fatto.

| script | motivo |
|---|---|
| `run_paper.py` | entrypoint operativo: il runner paper (systemd `oracle-paper`) |
| `run_paper_lane_b.py` | entrypoint operativo: runtime EOD Lane B (P1 Fase 0d) |
| `paper_report.py` | entrypoint operativo: report della sessione paper |
| `backfill_1m_ibkr_paper.py` | entrypoint operativo: backfill 1m (systemd timer) |
| `refresh_lake.py` | entrypoint operativo: aggiornamento del lake |
| `monitor_prop_rules.py` | entrypoint operativo: monitoraggio regole prop-firm |
| `run_bl726_prereg_qualification.py` | entrypoint operativo: il runner di qualifica canonico |
| `set_registry_state.py` | entrypoint operativo: transizione di stato del registry (BL-743) |
| `generate_alert_report.py` | entrypoint operativo: report degli alert |
| `register_thesis.py`, `record_outcome.py` | entrypoint operativi: trial ledger |
| `check_dataset_pin.py` | entrypoint operativo: guard del pin del dataset |
| `lake_status.py` | entrypoint operativo: copertura del lake per simbolo/timeframe |
| `start_ibkr_gateway.sh` | entrypoint operativo: avvio del gateway IBKR |
| `run_m31_candidate_sweep.sh`, `check_credentials.sh`, `check_env.sh` | entrypoint operativi: procedure manuali documentate |
| `build_*_registry.py`, `build_*_calendar.py`, `build_curated_contracts.py` | generatori: rigenerano artefatti committati |
| `fetch_firm_snapshots.py` | generatore: rigenera gli snapshot in `docs/firm_sources/` |
| `extract_snapshot_text.py` | generatore: rigenera i `.txt` accanto agli snapshot di `docs/firm_sources/` |
| `fetch_macro_events.py` | generatore: rigenera il calendario macro |
| `ui_extract_design_refs.py` | generatore: rigenera `docs/design-references/` |
| `measure/` | generatori: `config/boundary.snapshot.json` e i report di censimento |

## Sottodirectory

- `measure/` — gli strumenti di misura del repo (spec §1.4);
- `systemd/` — le unit installate dall'operatore;
- `archive/` — gli script di sprint conclusi. Non si eseguono: si consultano;
- `legacy/` — gli script pre-ristrutturazione, già congelati prima di questo piano;
- `crew/` — gli script del sistema crew/agent.
```

**Verificare ogni riga della tabella contro l'esistenza del file** prima di committare (`ls scripts/<nome>`): una tabella che nomina file inesistenti è la stessa deriva che questo task chiude. Se un entrypoint operativo non è in tabella perché non esiste, togliere anche la riga.

**Il caso di `run_paper_lane_b.py`.** È nella lista perché **P1 Task 9** lo crea. Se P1 non è ancora stato eseguito, il file non esiste e `test_every_allowed_name_exists` fallisce — la scelta è esplicita, non silenziosa:

- **P1 già eseguito** → la voce resta, il test passa;
- **P1 non ancora eseguito** → rimuovere la voce da `ALLOWED` **e** la riga dal README **adesso**, e ri-aggiungerla quando P1 atterra. Il test è fatto per rendere visibile questa scelta: un file ammesso che non esiste è una lista vecchia, e una lista vecchia è il problema che il gate esiste per impedire.

P1 e P2 sono indipendenti (spec §3.1): quale dei due arrivi prima è una decisione di chi esegue, e questa è l'unica voce che li tocca.

- [ ] **Step 4: Move everything else**

Per ogni file in `scripts/*` non presente in `ALLOWED`:

```bash
git mv scripts/<nome> scripts/archive/<nome>
```

Nessuna cancellazione, nessuna modifica al contenuto. Gli script in `scripts/archive/` non sono più eseguiti da nessuno — ma prima di spostarli verificare che nessuno li invochi:

```bash
grep -rn "<nome-script>" --include='*.yml' --include='*.sh' --include='*.service' --include='*.timer' --include='*.md' . 2>/dev/null | grep -v '\.venv\|\.omx\|trading-os/\|scripts/archive/'
```

Se compare un riferimento — systemd, runbook, CI — quello script **non si sposta**: è un entrypoint operativo che la lista non conosceva. Aggiungerlo a `ALLOWED` e al README.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/unit/test_scripts_admission.py -q`
Expected: PASS — 4 test.

Run: `ls scripts/*.py | wc -l`
Expected: 20 circa (da 118).

Run: `uv run pytest tests/ -q -x`
Expected: PASS. I test che importano `scripts.run_*` fallirebbero qui: se accade, quel modulo ha un consumatore nel confine e va trattato come Task 3-4 (il consumatore va spezzato), non spostato.

- [ ] **Step 6: Commit**

```bash
git add scripts tests/unit/test_scripts_admission.py
git commit -m "chore(P2): regola di ammissione a scripts/ e archivio degli sprint

118 script, di cui 51 run_*: gli sprint conclusi rendevano impossibile dire
quali siano gli entrypoint operativi. La regola: uno script o e' un entrypoint
operativo, o rigenera un artefatto committato.

~100 script spostati in scripts/archive/ con git mv - spostati, non
cancellati: un risultato di qualifica si legge meglio con accanto il codice
che l'ha prodotto. La lista ammessa vive nel test e nel README, e il test
tiene le due copie allineate."
```

---

## Task 9: shell vuote e scope dei tool

**Perché:** `probe/` (0 file), `orchestration/`, `research/`, `audit/` esistono solo come `__init__.py`, eppure sono nello scope di `mypy --strict`, di `import-linter` e del test di architettura. Un package vuoto nello scope di un controllo di architettura non protegge niente e occupa una riga in ogni review. `application/` **non** è in questa lista: è appena entrato nel confine con un ruolo vero (Task 6).

**Files:**
- Move: `audit/security-failopen-report.md` → già fatto in Task 7
- Delete (con `git rm`): `probe/`, `orchestration/`, `research/`, `audit/` — `__init__.py` e `__pycache__` soltanto
- Modify: `pyproject.toml` (`root_packages`, `[tool.setuptools.packages.find]`)
- Modify: `Makefile` (`typecheck`)
- Modify: `tests/unit/test_architecture_boundaries.py` (`FIRST_PARTY`, `ALLOWED`)
- Test: `tests/unit/test_no_empty_shells.py` (crea)

**Interfaces:**
- Consumes: niente.
- Produces: `FIRST_PARTY` senza `orchestration`/`research`/`audit`; `root_packages` senza `research`.

- [ ] **Step 1: Verify nothing imports them**

```bash
grep -rn "import audit\|from audit\|import orchestration\|from orchestration\|import research\|from research\|import probe\|from probe" --include='*.py' core market execution policy analytics agents apps alerting application scripts
```

Expected: **nessun risultato.** Se ne compare uno, quel package non è una shell vuota: è un modulo con un consumatore, e va tolto da questo task (annotare e proseguire con gli altri).

- [ ] **Step 2: Write the failing test**

Creare `tests/unit/test_no_empty_shells.py`:

```python
"""Niente package vuoti nello scope dei controlli di architettura.

`probe/`, `orchestration/`, `research/`, `audit/` esistevano solo come
`__init__.py`, e occupavano una riga in ogni review di architettura. Un
package vuoto nello scope di mypy strict e import-linter non protegge niente:
promette una struttura che non c'è.

Una shell vuota ha senso solo come segnaposto con un ADR dietro. Questa
lista è vuota, e va tenuta vuota.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Package ammessi a esistere senza codice, con la loro giustificazione.
ALLOWED_SHELLS: dict[str, str] = {}


def _first_party_packages() -> list[str]:
    return [
        "core",
        "market",
        "execution",
        "policy",
        "analytics",
        "agents",
        "apps",
        "alerting",
        "application",
        "genetics",
    ]


@pytest.mark.parametrize("package", _first_party_packages())
def test_package_has_code(package: str) -> None:
    base = REPO_ROOT / package
    assert base.is_dir(), f"{package}/ non esiste"
    python_files = [p for p in base.rglob("*.py") if "__pycache__" not in p.parts]
    non_init = [p for p in python_files if p.name != "__init__.py"]
    assert non_init, f"{package}/ contiene solo __init__.py: shell vuota"


@pytest.mark.parametrize("shell", sorted(ALLOWED_SHELLS))
def test_allowed_shell_has_a_reason(shell: str) -> None:
    assert ALLOWED_SHELLS[shell].strip(), f"{shell} è ammessa senza motivazione"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_no_empty_shells.py -q`
Expected: FAIL. `test_package_has_code` **passa** per tutti i package della lista — il test non copre `probe/`/`orchestration/`/`research/`/`audit/` perché non sono più first-party. La verifica dello Step 5 è quella che conta: il test è la regressione per il futuro, non la prova del taglio.

- [ ] **Step 4: Remove the shells and their registrations**

```bash
git rm -r --cached probe orchestration research audit
git rm -r probe orchestration research audit
```

Poi:

- `pyproject.toml`, `[tool.importlinter] root_packages`: rimuovere `"research"`;
- `pyproject.toml`, `[tool.setuptools.packages.find] include`: rimuovere `"research*"`, `"audit*"`, `"orchestration*"`;
- `Makefile`, `typecheck`: rimuovere `research/` e `audit/` (già fatto in Task 5 se il comando è stato eseguito alla lettera);
- `tests/unit/test_architecture_boundaries.py`: rimuovere `"audit"`, `"orchestration"`, `"research"` da `FIRST_PARTY` e le tre voci corrispondenti in `ALLOWED`, e la riga del docstring che dice *«``research/orchestration/audit`` are leaf placeholders today»*;
- aggiornare il commento di testa di `pyproject.toml` sopra `root_packages` se nomina i package rimossi.

- [ ] **Step 5: Verify the removal is clean**

```bash
uv run ruff check .
uv run mypy core/ market/ analytics/ execution/ genetics/ agents/ policy/ application/ alerting/ apps/ scripts/measure/
uv run lint-imports
uv run pytest tests/unit/test_architecture_boundaries.py tests/unit/test_no_empty_shells.py -q
```

Expected: tutti exit 0. `lint-imports` fallirebbe con *«Module 'research' does not exist»* se `root_packages` non fosse stato potato.

Run: `uv run pytest tests/ -q`
Expected: PASS — 3.681 test verdi.

- [ ] **Step 6: Commit**

```bash
git add -A probe orchestration research audit pyproject.toml Makefile tests/unit/test_architecture_boundaries.py tests/unit/test_no_empty_shells.py
git commit -m "chore(P2): rimosse le shell vuote con i loro registri

probe/ (0 file), orchestration/, research/, audit/ esistevano solo come
__init__.py, e occupavano una riga in ogni review: nello scope di mypy
strict, import-linter e del test di architettura. Un package vuoto non
protegge niente - promette una struttura che non c'e'.

Tolti da root_packages, da setuptools.packages.find, dal typecheck e da
FIRST_PARTY. Il report di audit/ era gia' stato spostato in docs/reviews/
in Task 7: nessun documento cancellato.

Il test test_no_empty_shells.py tiene la lista ammessa vuota, cosi' la
prossima shell vuota si annuncia invece di accumularsi."
```

---

## Task 10: igiene fisica e consegna dei worktree

**Perché:** 6,8 GB in `.omx/` (con tre `.venv` da 2,5 GB per-worktree), 912 MB di `.lint_venv`, 252 MB di `.mypy_cache`. La rete di sicurezza — 3.681 test in 4m25s — rende questo lavoro a basso rischio, ma **non è lavoro del run autonomo**: `git worktree remove` è esplicitamente fuori (§5). Questo task misura, rimuove ciò che è rigenerabile senza toccare la storia git, e **consegna i comandi** per il resto.

**Files:**
- Modify: `.gitignore` (se serve — `.scratch/` è già alla riga 59)
- Create: `docs/runbooks/repo-cleanup.md` (i comandi da eseguire con l'utente presente)
- Delete: cache rigenerabili (`.mypy_cache`, `.ruff_cache`, `.pytest_cache`, `.coverage`, `oracle.egg-info`, `.import_linter_cache`, `__pycache__`, `checkpoints/`)

**Interfaces:**
- Consumes: `scripts/measure/census.py`, `scripts/measure/dirloc.py` (Task 1).
- Produces: `docs/runbooks/repo-cleanup.md` con i comandi di rimozione dei worktree.

- [ ] **Step 1: Measure before**

```bash
du -sh .omx .lint_venv .mypy_cache .ruff_cache .pytest_cache .coverage checkpoints oracle.egg-info .import_linter_cache .venv 2>/dev/null
du -sh .
```

Riportare i numeri in testa a `docs/runbooks/repo-cleanup.md`. Misurato durante la stesura di questo piano, al commit `f3d5edd`:

```
6,8G  .omx          7,9G  .venv        912M  .lint_venv
252M  .mypy_cache   3,8M  .ruff_cache  360K  .pytest_cache
320K  .coverage      56K  checkpoints    32K  oracle.egg-info
124K  .import_linter_cache
```

- [ ] **Step 2: Remove the regenerable caches**

```bash
rm -rf .mypy_cache .ruff_cache .pytest_cache .coverage oracle.egg-info .import_linter_cache checkpoints
find . -type d -name __pycache__ -not -path './.venv/*' -not -path './.omx/*' -not -path './.lint_venv/*' -print | xargs rm -rf
```

Tutto ciò che si rimuove qui è **rigenerabile**: le cache si ricostruiscono al primo comando, `checkpoints/` è residuo, `oracle.egg-info` è un artefatto di build. Niente di tutto questo è nella storia git.

- [ ] **Step 3: Verify nothing broke**

```bash
uv run pytest tests/ -q
uv run ruff check .
du -sh .mypy_cache .ruff_cache .pytest_cache 2>/dev/null
```

Expected: test verdi (le cache si ricreano), `du` riporta le dimensioni ricostruite.

- [ ] **Step 4: Write the handoff runbook**

Creare `docs/runbooks/repo-cleanup.md`:

```markdown
# Pulizia del repository — i comandi che richiedono l'utente presente

> Spec §5: `git worktree remove`, `git branch -D` e il prune dei branch sono
> **fuori dal run autonomo**. Questo runbook li consegna, non li esegue.

## Stato misurato (2026-09-17, commit `f3d5edd`)

| | |
|---|---|
| `.omx/` (3 worktree registrati, `.venv` da 2,5 GB l'uno) | 6,8 GB |
| `.lint_venv/` (secondo venv, solo per il lint) | 912 MB |
| `.mypy_cache/` | 252 MB |
| `.ruff_cache/`, `.pytest_cache/`, `.coverage` | ~4,2 MB |
| `checkpoints/`, `oracle.egg-info`, `.import_linter_cache` | ~212 KB |
| worktree `/tmp/oracle-trading-wt` | prunable |

Le cache sono già state rimosse dal run autonomo (Task 10 del piano P2).
Restano `.omx/`, `.lint_venv/` e i worktree.

## I comandi

Prima di eseguirli, verificare che non ci sia lavoro non committato nei
worktree — `git worktree remove` su un albero sporco fallisce, ed è la
protezione che vogliamo, non un ostacolo.

```bash
# 1. Cosa c'è nei worktree
git worktree list
git -C .omx/team/restore-the-oracle-tr-1f020de5/worktrees/worker-1 status --porcelain
git -C .omx/team/restore-the-oracle-tr-1f020de5/worktrees/worker-2 status --porcelain
git -C .omx/team/restore-the-oracle-tr-1f020de5/worktrees/worker-3 status --porcelain

# 2. Il worktree prunable
git worktree prune --dry-run
git worktree prune

# 3. I tre worktree di .omx (solo se gli alberi sopra sono puliti)
git worktree remove .omx/team/restore-the-oracle-tr-1f020de5/worktrees/worker-1
git worktree remove .omx/team/restore-the-oracle-tr-1f020de5/worktrees/worker-2
git worktree remove .omx/team/restore-the-oracle-tr-1f020de5/worktrees/worker-3

# 4. Il resto di .omx/
du -sh .omx
rm -rf .omx

# 5. Il secondo venv, che esiste solo per il lint
du -sh .lint_venv
rm -rf .lint_venv

# 6. Misurare dopo
du -sh .
```

## Il branch `deep-task-a`

`git worktree prune` libera `/tmp/oracle-trading-wt`, ma il branch
`deep-task-a` (commit `f7364ac`, «8/8 FAIL con evidenza» su ADR-016)
resta. È un **risultato negativo** — cioè un risultato — e la decisione se
tenerlo o rimuoverlo si prende con l'utente presente: `git branch -D` è
fuori dal run autonomo (§5).

## La decisione sui 63 commit non mergiati

`feat/p1-metrics-truth` è 63 commit avanti su `main`, che non è quindi un
riferimento utilizzabile (spec §6 R5). Dopo la Fase 2 la decisione di merge
si prende esplicitamente, con l'utente presente. **Non è materia di questo
piano.**
```

- [ ] **Step 5: Commit**

```bash
git add docs/runbooks/repo-cleanup.md
git commit -m "chore(P2): igiene fisica e consegna dei worktree

Le cache rigenerabili sono rimosse dal run autonomo: .mypy_cache (252 MB),
.ruff_cache, .pytest_cache, .coverage, oracle.egg-info, checkpoints,
__pycache__.

I worktree e .omx/ (6,8 GB) no: git worktree remove e' fuori dal run
autonomo (spec §5). docs/runbooks/repo-cleanup.md li consegna con i comandi
e con lo stato misurato, insieme alla nota sul branch deep-task-a - che e'
un risultato negativo, quindi un risultato, e si decide con l'utente
presente."
```

---

## Self-Review

**1. Copertura della spec**

| Requisito spec | Task |
|---|---|
| §0 — promuovere gli strumenti di misura da `.scratch/` a `scripts/measure/` | 1 |
| §1.4 — il confine dichiarato, con lista di esclusione generata | 2 |
| §1.4 — `analytics/strategy/`: lista generata, non a mano | 2 (regola) + 4 (test) |
| §2.1 — Contratto A: chiusura del confine, import-linter + test | 4 (test), 5 (contratto CI) |
| §2.1 — split del CLI in `oracle` / `oracle-lab` | 3 |
| §2.1 — Contratto B: percorso ordini | 6 |
| §2.1 — inversione della dipendenza `lane_b_adapter → execution` | 6 |
| §3 Fase 1 — `.omx/`, `.lint_venv/`, cache | 10 |
| §3 Fase 1 — documenti: `docs/INDEX.md`, BACKLOG per area, ROADMAP potato, doc sciolti ricollocati | 7 |
| §3 Fase 1 — script 126 → ~15, con la regola di ammissione | 8 |
| §3 Fase 1 — shell vuote | 9 |
| §3 Fase 1 — branch: si decide con l'utente presente | 10 (runbook, non eseguito) |
| §3 Fase 2 — i due contratti in CI, 3.681 test verdi | 5, 6 |
| §4 — `du` misurato prima/dopo | 10, Step 1 e 6 |
| §5 — i guardrail del run autonomo | Global Constraints, Task 10 Step 4 |

**Non coperto da P2, e scritto in P3:** Fase 0b (verifica G7-CFD, con il popolamento di `allowed_products` che richiede l'ADR imposto da PROJECT.md) e Fase 3 (archivio con tag di `genetics/` ed `experiments/`, ricerca esterna, sostituzioni OSS).

**2. Placeholder scan**

Nessun `TBD`/`TODO`. I punti che a prima vista sembrano segnaposto hanno una procedura che li risolve:

- i numeri attesi di Task 2 Step 4 sono **misurati** al commit `f3d5edd` e riprodotti durante la stesura, con l'istruzione esplicita di trattare una differenza come un arco nuovo da chiudere, non come un numero da aggiornare;
- `ALLOWED` in Task 8 è una lista completa di nomi reali, con il comando che verifica l'esistenza di ciascuno (Step 3 chiusura) e il test `test_every_allowed_name_exists`;
- il corpo da spostare in Task 3 (CLI) è **copiato e potato**, non riscritto: la procedura in 6 passi dice esattamente quali subparser e quali handler restano dove, e i test di Step 1 lo verificano per nome;
- `docs/INDEX.md` in Task 7 ha la tabella canonica con l'istruzione di **verificarla contro `ls docs/`** prima di scrivere il file, e di correggere la tabella invece di creare il documento.

**3. Coerenza dei tipi**

- `module_name` / `load_modules` / `import_graph` / `closure` — definiti in Task 1, usati identici in Task 2 (`test_partition_is_total_and_disjoint`), Task 3 (`_graph`), Task 4 (`crossings`), Task 5.
- `BoundaryRule.classify(mods, graph)` — Task 1; chiamata in Task 2, 3, 4 con la stessa coppia di argomenti, nello stesso ordine.
- `BoundaryRule.crossings(mods, graph) -> tuple[tuple[str, str], ...]` — Task 1; Task 4 ne consuma i `(src, dst)` con unpacking a due elementi in `test_agents_does_not_reach_genetics` e `test_the_lab_cli_is_the_only_apps_module_outside`. Coerente.
- `BoundaryRule.off_path_strategy(mods, graph) -> list[str]` — Task 1; Task 2 lo confronta con `snapshot["strategy_offpath"]`, che `measure()` produce dallo stesso metodo. Coerente.
- `marker of Rule`: `outside_modules` è `tuple[str, ...]` in entrambi i costruttori — quello diretto nel test e quello da YAML, che fa `tuple(raw.get("outside_modules") or ())`. Coerente.
- `config/boundary.snapshot.json` — chiavi `strategy_offpath`, `inside_modules`, `inside_loc`, `outside_modules`, `outside_loc`, `crossings`; lette in Task 2 (`strategy_offpath`, `inside_modules`, `outside_modules`, `crossings`), Task 4 (`crossings`), Task 5 (`crossings` via `--check`). Coerente con `CHECKED_KEYS`.
- `application.contracts.OrderIntent` — definito in Task 6 Step 3, ri-esportato in Step 4, consumato da `analytics/strategy/lane_b_adapter.py` in Step 5 e asserito per identità in Step 1. Coerente.
- `make contracts` / `make boundary` — definiti in Task 5 Step 5, usati in Step 6.

**4. Dipendenze fra task**

```
Task 1 (motore di misura)
  └─> Task 2 (confine dichiarato + snapshot)
        ├─> Task 3 (split CLI)  ──┐
        ─> Task 4 (agents/genetic) ──┴─> Task 5 (Contratto A)
Task 6 (Contratto B) — indipendente, richiede solo Task 1-2 per il test
Task 7 (documenti) — indipendente
Task 8 (script) — indipendente
Task 9 (shell vuote) — richiede Task 7 (lo spostamento del report di audit/)
Task 10 (fisica) — indipendente
```

Il ramo 1-2-3-4-5 deve procedere in ordine: lo snapshot di Task 2 registra i 7 archi, e ogni task successivo lo rigenera riducendoli. Il ramo 6 e i rami 7-8-10 sono eseguibili in parallelo. Task 9 dipende da Task 7 solo per una riga.

**5. Cosa questo piano NON fa**

Non riduce il confine. A 328 moduli / 48.207 LOC dentro, **il confine certifica, non distilla** — ed è la spec §1.4 a dirlo per prima: *«a questa ampiezza il confine non distilla, certifica. Il suo valore è la regola di chiusura, lo split del CLI, e l'esclusione definitiva degli off-path. La riduzione vera deve venire dalle Fasi 1 e 3.»* Fase 1 è qui e riduce la *leggibilità* (documenti, script, shell), non i moduli. La riduzione dei moduli è Fase 3, in P3, e dipende da un tag e da una decisione, non da questo piano.

Non fa nemmeno la pulizia dei worktree, e non per dimenticanza: `git worktree remove` è nella lista §5 di ciò che appartiene a una sessione con l'utente presente. Il runbook di Task 10 lo consegna con lo stato misurato.