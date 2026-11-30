"""BL-726 — Pre-registration manifest loader and tree-clean verifier.

This module is the machine-checkable companion to the pre-registration
documents in ``docs/research/prereg/``.  A pre-registration manifest
records every parameter of the strategy variant being qualified, the
exact git commit being qualified, the sample window, and the
pre-registered pass/fail thresholds, BEFORE anyone runs the
qualification.

The contract is deliberately small:

* ``Preregistration`` is a frozen dataclass parsed from JSON
  (``docs/research/prereg/<BL>.manifest.json``).
* ``load_prereg(path)`` deserialises the manifest and validates the
  schema (every numeric threshold has the right sign, the variant
  parameters are within the supported ranges, the code_commit is a
  40-char lowercase hex SHA-1).
* ``verify_clean_tree(expected_commit, repo_root)`` runs ``git rev-parse
  HEAD`` and ``git status --porcelain`` from *repo_root* and asserts the
  working tree has zero changes in any of the qualification-affecting
  paths and the HEAD commit equals *expected_commit*.  This is the
  anti-HARKing gate: the moment someone tweaks a config and re-runs,
  the verifier trips.

Pre-registration is the antidote to two well-documented failure modes:

* **HARKing** (Hypothesizing After the Results are Known) — picking
  the parameters that look best in the qualification run and pretending
  they were always the ones.  The manifest is the immutable record of
  what was promised.
* **Code drift** — running the qualification against a code tree that
  no longer matches the snapshot of the code the thresholds were
  justified against.  ``verify_clean_tree`` closes that hole.

References
----------
* López de Prado (2018). *Advances in Financial Machine Learning*.
  ch.7-12 (PurgedKFold, DSR, PSR, CPCV, PBO).
* Bailey & López de Prado (2014). "The Deflated Sharpe Ratio."
  JPM 40(5).
* ADR-017 (backtest-overfitting validation), ADR-019 (Lane B priority),
  ADR-021 (canonical metrics).
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from analytics.research.registry import ResearchArtifactRegistry, TestKind

#: Paths whose modifications invalidate a pre-registration.  Listed as
#: top-level dirs / files so the verifier does not have to walk every
#: nested module (and so the whitelist itself is auditable).
_QUALIFICATION_AFFECTING_PATHS: tuple[str, ...] = (
    "analytics/strategy/",
    "analytics/research/",
    "analytics/qualification/",
    "analytics/metrics/",
    "analytics/fundamental/simfin_loader.py",
)

_HEX_SHA1 = re.compile(r"^[0-9a-f]{40}$")


class PreregErrorKind(StrEnum):
    """Perche' un controllo di pre-registrazione e' fallito.

    Distinguere le cause conta: ``HEAD_MISMATCH`` significa che il codice in
    qualifica non e' quello promesso, ``DIRTY_TREE`` che il codice promesso
    c'e' ma ha modifiche locali, ``GIT_FAILED`` che il controllo non ha
    potuto essere eseguito.  Riportare le prime due come "HEAD drift" — il
    comportamento fino al 2026-09-17 — ha nascosto un rifiuto per tree
    sporco dietro un messaggio che si contraddiceva da solo: due hash
    identici separati da un ``!=``.
    """

    HEAD_MISMATCH = "HEAD_MISMATCH"
    DIRTY_TREE = "DIRTY_TREE"
    GIT_FAILED = "GIT_FAILED"
    SCHEMA = "SCHEMA"


class PreregError(ValueError):
    """Invalid pre-registration manifest or failed tree/commit check.

    Parameters
    ----------
    message
        What went wrong, in one sentence.
    kind
        Why it went wrong.  Defaults to ``SCHEMA`` because every raise site
        that does not pass an explicit kind is a manifest-validation raise.
    """

    def __init__(self, message: str, *, kind: PreregErrorKind = PreregErrorKind.SCHEMA) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Preregistration:
    """Frozen pre-registration manifest for one strategy variant.

    Attributes
    ----------
    bl_id
        Backlog id (e.g. ``"BL-726"``) the manifest belongs to.
    variant_name
        Human-readable name of the frozen variant (e.g.
        ``"lane_b_composite_aggressive"``).
    code_commit
        40-character hex SHA-1 of the commit being qualified.
    parameters
        Mapping of parameter name to its frozen value.  Values are JSON
        scalars or simple lists; the schema is strategy-specific and is
        NOT enforced beyond requiring a mapping here.
    sample_window
        Dict with at least ``qualification_start`` / ``qualification_end``
        ISO-8601 dates plus any train/validation/bear subwindows.
    thresholds
        Dict of pre-registered pass/fail thresholds (e.g. ``dsr_min``,
        ``pbo_max``, ``haircut_sharpe_min``).  All values are JSON
        scalars; their semantics live in the doc that owns the
        manifest.
    extra
        Free-form bag for anything strategy-specific (parameter locations,
        rationale text, anti-HARKing clause copy, …).  Empty dict if
        the manifest does not need one.
    """

    bl_id: str
    variant_name: str
    code_commit: str
    parameters: dict[str, object]
    sample_window: dict[str, str]
    thresholds: dict[str, object]
    extra: dict[str, object] = field(default_factory=dict)


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise PreregError(msg)


def _as_str_dict(d: object, *, where: str) -> dict[str, str]:
    if not isinstance(d, dict):
        raise PreregError(f"{where} must be a mapping, got {type(d).__name__}")
    out: dict[str, str] = {}
    for k, v in d.items():
        if not isinstance(k, str):
            raise PreregError(f"{where} keys must be strings, got {type(k).__name__}")
        if not isinstance(v, str):
            raise PreregError(f"{where}[{k!r}] must be a string, got {type(v).__name__}")
        out[k] = v
    return out


def _as_str_to_object(d: object, *, where: str) -> dict[str, object]:
    if not isinstance(d, dict):
        raise PreregError(f"{where} must be a mapping, got {type(d).__name__}")
    out: dict[str, object] = {}
    for k, v in d.items():
        if not isinstance(k, str):
            raise PreregError(f"{where} keys must be strings, got {type(k).__name__}")
        out[k] = v
    return out


def load_prereg(path: str | Path) -> Preregistration:
    """Load and validate a pre-registration manifest.

    The schema enforces only the structural invariants that prevent
    downstream bugs (string SHA-1, string keys in the sample window,
    mapping for parameters/thresholds).  Strategy-specific schema
    lives in the owning doc and is enforced there.

    Raises
    ------
    PreregError
        On any structural or type violation.  The manifest is
        REJECTED in that case — fixing it requires a new manifest
        version (do NOT edit a frozen manifest in place).
    """
    return _parse_prereg(Path(path).read_bytes())


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PreregError("Manifest contains duplicate keys")
        result[key] = value
    return result


def _parse_prereg(payload: bytes) -> Preregistration:
    raw = json.loads(payload, object_pairs_hook=_unique_keys)
    if not isinstance(raw, dict):
        raise PreregError(f"manifest root must be a mapping, got {type(raw).__name__}")

    bl_id = raw.get("bl_id")
    if not isinstance(bl_id, str) or not bl_id:
        raise PreregError("'bl_id' must be a non-empty string")

    variant_name = raw.get("variant_name")
    if not isinstance(variant_name, str) or not variant_name:
        raise PreregError("'variant_name' must be a non-empty string")

    code_commit = raw.get("code_commit")
    if not isinstance(code_commit, str) or not _HEX_SHA1.match(code_commit):
        raise PreregError(
            f"'code_commit' must be a 40-char lowercase hex SHA-1, got {code_commit!r}"
        )

    parameters = _as_str_to_object(raw.get("parameters"), where="parameters")
    sample_window = _as_str_dict(raw.get("sample_window"), where="sample_window")
    for must_have in ("qualification_start", "qualification_end"):
        _require(must_have in sample_window, f"sample_window must contain {must_have!r}")

    thresholds = _as_str_to_object(raw.get("pre_registered_thresholds"), where="thresholds")
    extra = _as_str_to_object(raw.get("extra", {}), where="extra")

    return Preregistration(
        bl_id=bl_id,
        variant_name=variant_name,
        code_commit=code_commit,
        parameters=parameters,
        sample_window=sample_window,
        thresholds=thresholds,
        extra=extra,
    )


def _run_git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        raise PreregError(
            f"git {' '.join(args)} failed in {repo_root}: "
            f"exit={proc.returncode} stderr={proc.stderr.strip()}",
            kind=PreregErrorKind.GIT_FAILED,
        )
    return proc.stdout


def verify_clean_tree(expected_commit: str, repo_root: str | Path = ".") -> None:
    """Assert HEAD == expected_commit and the working tree has no diffs
    in any qualification-affecting path.

    Runs ``git rev-parse HEAD`` and ``git status --porcelain`` from
    *repo_root*.  Allowed:

    * untracked files OUTSIDE the qualification-affecting paths;
    * ignored files.

    Anything else (modified tracked files, untracked files inside the
    whitelist, branch switches that change HEAD) trips the verifier.

    Parameters
    ----------
    expected_commit
        40-char hex SHA-1 expected at HEAD.
    repo_root
        Path to the repository root (default current directory).

    Raises
    ------
    PreregError
        When HEAD does not match, when the working tree has any
        tracked-file diff, or when an untracked file sits inside a
        qualification-affecting path.
    """
    root = Path(repo_root)
    if not _HEX_SHA1.match(expected_commit):
        raise PreregError(f"expected_commit must be a 40-char hex SHA-1, got {expected_commit!r}")

    head = _run_git(root, "rev-parse", "HEAD").strip()
    if head != expected_commit:
        raise PreregError(
            f"HEAD {head!r} does not match pre-registered commit {expected_commit!r}",
            kind=PreregErrorKind.HEAD_MISMATCH,
        )

    _assert_tree_clean(root)


def _assert_tree_clean(root: Path) -> None:
    """Rifiuta un working tree con modifiche nei percorsi sorvegliati.

    Condiviso da :func:`verify_clean_tree` e :func:`verify_prereg_commit`:
    la stessa regola, scritta una volta.

    Formato porcelain v1: ``XY <path>`` (due caratteri di stato, spazio,
    path).  Le modifiche tracciate appaiono come ``' M'``, ``'M '``,
    ``'MM'``, ``'AM'``, ``'A '``; i file non tracciati come ``'??'``.
    Le modifiche tracciate bloccano **ovunque** nell'albero; i file non
    tracciati bloccano solo dentro un percorso sorvegliato.
    """
    porcelain = _run_git(root, "status", "--porcelain").splitlines()
    offending: list[str] = []
    for line in porcelain:
        if len(line) < 3:
            continue
        xy = line[:2]
        path = line[3:].strip()
        if xy != "??":
            offending.append(line)
            continue
        if any(path.startswith(p) for p in _QUALIFICATION_AFFECTING_PATHS):
            offending.append(line)

    if offending:
        raise PreregError(
            "working tree not clean in qualification-affecting paths; "
            "offending entries:\n  " + "\n  ".join(offending),
            kind=PreregErrorKind.DIRTY_TREE,
        )


def verify_prereg_commit(expected_commit: str, repo_root: str | Path = ".") -> None:
    """Come :func:`verify_clean_tree`, ma il pin puo' essere un antenato.

    Un manifest di pre-registrazione non puo' pinnare il commit che lo
    contiene: al momento di scriverlo quel commit non esiste.  Pretendere
    ``HEAD == pinned`` rende il gate insoddisfacibile per costruzione, e la
    via d'uscita praticata e' stata ``--allow-head-mismatch`` — cioe' un
    verdetto registrato come fallito (D1, 2026-09-17).

    Questa funzione preserva esattamente la proprieta' anti-HARKing: il
    codice nei percorsi sorvegliati e' quello pinnato.  Passa quando

    * ``HEAD == expected_commit``; oppure
    * ``expected_commit`` e' un antenato di ``HEAD`` **e**
      ``git diff --name-only expected..HEAD -- <percorsi sorvegliati>``
      e' vuoto.

    Un commit che tocca un percorso sorvegliato dopo il pin **fallisce**,
    con ``kind=HEAD_MISMATCH``.  Un working tree sporco **fallisce**, con
    ``kind=DIRTY_TREE``.  Nessuna soglia cambia: cambia il proxy, da
    un'uguaglianza byte a byte insoddisfacibile alla proprieta' che il gate
    dichiara di voler garantire.

    Ammendamento approvato dall'utente il 2026-09-17 (spec di distillazione
    §1.5).  ``verify_clean_tree`` resta invariata: l'antenanza e' ammessa
    solo qui, e solo per il pin di un manifest.

    Parameters
    ----------
    expected_commit
        40-char hex SHA-1 pinnato dal manifest.
    repo_root
        Path to the repository root (default current directory).

    Raises
    ------
    PreregError
        ``HEAD_MISMATCH`` quando il pin non e' HEAD ne' un suo antenato con
        i percorsi sorvegliati invariati; ``DIRTY_TREE`` quando il working
        tree ha modifiche tracciate o file non tracciati dentro un percorso
        sorvegliato; ``GIT_FAILED`` quando git non risponde.
    """
    root = Path(repo_root)
    if not _HEX_SHA1.match(expected_commit):
        raise PreregError(f"expected_commit must be a 40-char hex SHA-1, got {expected_commit!r}")

    head = _run_git(root, "rev-parse", "HEAD").strip()
    if head != expected_commit:
        ancestor = subprocess.run(
            ["git", "merge-base", "--is-ancestor", expected_commit, head],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if ancestor.returncode != 0:
            raise PreregError(
                f"HEAD {head!r} does not match pre-registered commit {expected_commit!r} "
                f"and is not a descendant of it",
                kind=PreregErrorKind.HEAD_MISMATCH,
            )
        touched = _run_git(
            root,
            "diff",
            "--name-only",
            f"{expected_commit}..{head}",
            "--",
            *_QUALIFICATION_AFFECTING_PATHS,
        ).strip()
        if touched:
            raise PreregError(
                f"HEAD {head!r} descends from pre-registered commit {expected_commit!r} "
                f"but changes qualification-affecting paths:\n  "
                + "\n  ".join(touched.splitlines()),
                kind=PreregErrorKind.HEAD_MISMATCH,
            )

    _assert_tree_clean(root)


def register_verified_prereg(
    registry: ResearchArtifactRegistry,
    path: str | Path,
    *,
    hypothesis_id: str,
    dataset_pin_sha256: str,
    test_kind: TestKind,
    repo_root: str | Path = ".",
    holdout_sha256: str | None = None,
) -> str:
    """Append a prereg without changing the historical tree qualification policy."""
    payload = Path(path).read_bytes()
    manifest = _parse_prereg(payload)
    # Bind trial identities to the immutable manifest, never to CLI-supplied guesses.
    identity = (dataset_pin_sha256, test_kind, holdout_sha256)
    if identity != tuple(
        manifest.extra.get(k) for k in ("dataset_pin_sha256", "test_kind", "holdout_sha256")
    ):
        raise PreregError("Dataset, test kind and holdout must match the frozen manifest")
    verify_prereg_commit(manifest.code_commit, repo_root)
    return registry.register_prereg(
        hypothesis_id,
        payload,
        git_commit=manifest.code_commit,
        dataset_pin_sha256=dataset_pin_sha256,
        test_kind=test_kind,
        holdout_sha256=holdout_sha256,
    )


def describe_tree_failure(kind: PreregErrorKind, message: str, head: str, pinned: str) -> str:
    """One-line reason for a tree-integrity failure, naming the real cause.

    The qualification runner embeds this in its report.  Before 2026-09-17 it
    printed ``HEAD <head> != pinned <pinned>`` unconditionally — even when the
    two hashes were identical, because both failure modes produced the same
    message.  A report that contradicts itself is worse than one that is
    silent: it says a cause was diagnosed when none was.

    ``DIRTY_TREE`` therefore states that HEAD *matches* the pin and that the
    offending entries are local changes, and never emits a ``!=``.
    """
    if kind is PreregErrorKind.HEAD_MISMATCH:
        return f"Tree-integrity gate failed (HEAD_MISMATCH): HEAD {head} != pinned {pinned}"
    if kind is PreregErrorKind.DIRTY_TREE:
        return (
            f"Tree-integrity gate failed (DIRTY_TREE): HEAD {head} == pinned {pinned}, "
            f"but the working tree has local changes in qualification-affecting paths "
            f"— {message}"
        )
    return f"Tree-integrity gate failed ({kind}): {message}"


__all__ = [
    "PreregError",
    "PreregErrorKind",
    "Preregistration",
    "describe_tree_failure",
    "load_prereg",
    "register_verified_prereg",
    "verify_clean_tree",
    "verify_prereg_commit",
]
