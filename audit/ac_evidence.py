"""Strict §0 run receipts and evidence packages; no approval or activation authority."""

from __future__ import annotations

import gzip
import io
import json
import math
import re
import shlex
import subprocess
import xml.etree.ElementTree as ET
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Any

EVIDENCE_DIR = Path("docs/evidence/ac")
REVIEWER = "PENDING_HUMAN_SIGN_OFF"
PENDING = "TECHNICAL_EVIDENCE_COLLECTED_PENDING_REVIEW"
PARTIAL = "PARTIAL_SCOPE"
DRAFT = "DRAFT_HARNESS_VERIFIED_PENDING_FREEZE"
RECEIPT_VERSION = "oracle.ac.run.v2"
PACKAGE_VERSION = "oracle.ac.evidence.v2"
MANIFEST = "SHA256SUMS"
SANITIZED_PATH = "<sanitized-venv-path>"
SUITES = ("full", "marked", "offline", "prices", "ablation")
AC07_DRAFTS = {
    kind: f"docs/research/prereg/INTEL-AC07-{kind.upper()}-DRAFT.md" for kind in ("alpha", "veto")
}
IMAGES = {"postgres": "postgres:17-alpine", "nats": "nats:2.11-alpine"}
ARTIFACTS = (
    *(f"{suite}.{suffix}" for suite in SUITES for suffix in ("xml", "log", "nodeids.txt")),
    "audit.json",
    "audit.log",
    "replay.log",
    "replay/outputs.sha256",
    *(
        f"replay/{stem}-{seed}.{suffix}"
        for seed in (1, 9999)
        for stem, suffix in (("raw", "json"), ("raw", "md"), ("replay", "json"))
    ),
)
_GIT_SHA = re.compile(r"[0-9a-f]{40}")
_SHA = re.compile(r"[0-9a-f]{64}")


def json_bytes(document: object) -> bytes:
    return (json.dumps(document, allow_nan=False, indent=2, sort_keys=True) + "\n").encode()


def sha(data: bytes) -> str:
    return sha256(data).hexdigest()


def receipt_command(env: dict[str, str], argv: list[str]) -> str:
    """Redact only the PATH assignment in the recorded command, not the exec env."""
    if "PATH" not in env:
        raise ValueError("Expected a PATH assignment in the executed environment")
    return shlex.join(
        [
            "env",
            "-i",
            *(f"{k}={SANITIZED_PATH if k == 'PATH' else v}" for k, v in env.items()),
            *argv,
        ]
    )


def _sanitized_command(command: str) -> bool:
    prefix, flags, *args = shlex.split(command)
    if (prefix, flags) != ("env", "-i"):
        return False
    paths = []
    for token in args:
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            break
        if token.startswith("PATH="):
            paths.append(token)
    return paths == [f"PATH={SANITIZED_PATH}"]


def _require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL)


def tracked(root: Path, section: Path) -> set[str]:
    return set(git(root, "ls-files", "-z", "--", str(section)).decode().split("\0")) - {""}


def safe_bytes(root: Path, relative: str) -> bytes:
    path = Path(relative)
    _require(not path.is_absolute() and ".." not in path.parts, "unsafe evidence path")
    for level in range(1, len(path.parts) + 1):
        _require(not (root / Path(*path.parts[:level])).is_symlink(), "symlink in evidence path")
    file = root / path
    _require(
        file.is_file() and file.stat().st_size <= 16_000_000, f"invalid evidence file: {relative}"
    )
    return file.read_bytes()


def storage_path(name: str) -> str:
    return f"raw/{name}.gz"


def hash_manifest(files: dict[str, bytes]) -> bytes:
    return "".join(f"{sha(data)}  {path}\n" for path, data in sorted(files.items())).encode()


def cases_from_junit(data: bytes) -> tuple[dict[str, int], dict[str, dict[str, str]]]:
    _require(b"<!DOCTYPE" not in data and b"<!ENTITY" not in data, "invalid JUnit XML")
    root = ET.fromstring(data)
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    _require(len(suites) == 1, "expected one pytest JUnit suite")
    suite = suites[0]
    cases = suite.findall("testcase")
    counts = {
        "selected": len(cases),
        "executed": sum(c.find("skipped") is None and c.find("error") is None for c in cases),
        "skipped": sum(c.find("skipped") is not None for c in cases),
        "failed": sum(c.find("failure") is not None for c in cases),
        "errors": sum(c.find("error") is not None for c in cases),
    }
    for kind, attr in (
        ("selected", "tests"),
        ("skipped", "skipped"),
        ("failed", "failures"),
        ("errors", "errors"),
    ):
        _require(int(suite.attrib[attr]) == counts[kind], f"JUnit {kind} mismatch")
    _require(
        counts["selected"] > 0
        and counts["executed"] == counts["selected"]
        and not (counts["skipped"] or counts["failed"] or counts["errors"]),
        f"empty, failed or skipped suite: {counts}",
    )
    observed: dict[str, dict[str, str]] = {}
    for c in cases:
        cls, name = c.attrib["classname"], c.attrib["name"]
        # xunit1 includes the source path, and the class suffix is preserved.
        path = c.attrib.get("file")
        if path is None or not path.startswith("tests/") or not path.endswith(".py"):
            raise ValueError("JUnit source path missing")
        mod = path.removesuffix(".py").replace("/", ".")
        _require(cls == mod or cls.startswith(mod + "."), "JUnit classname mismatch")
        classnames = cls.removeprefix(mod).strip(".").split(".") if cls != mod else []
        nodeid = "::".join((path, *classnames, name))
        _require(nodeid not in observed, f"duplicate JUnit nodeid: {nodeid}")
        props = c.findall("properties/property")
        value = {p.attrib["name"]: p.attrib["value"] for p in props}
        _require(len(value) == len(props), f"duplicate JUnit properties: {nodeid}")
        observed[nodeid] = value
    return counts, observed


def nodeids_bytes(cases: dict[str, dict[str, str]]) -> bytes:
    return ("\n".join(sorted(cases)) + "\n").encode()


def docker_versions(log: str) -> dict[str, str]:
    postgres = re.search(r"^postgres \(PostgreSQL\) (17\.\d+)\b", log, re.MULTILINE)
    nats = re.search(r"^nats-server: v(2\.11\.\d+)\b", log, re.MULTILINE)
    if postgres is None or nats is None:
        raise ValueError("disposable image versions not observed")
    _require("PG_READY_INSIDE_DISPOSABLE_CONTAINER" in log, "missing disposable startup proof")
    _require(
        all(
            f"{i}:{name}:verified" in log
            for i, name in enumerate(
                (
                    "schema.sql",
                    "002_paper_execution_state.sql",
                    "003_intel_shadow_state.sql",
                    "004_promotion_rollback_state.sql",
                ),
                start=1,
            )
        ),
        "disposable migrations not verified",
    )
    return {"postgres": postgres[1], "nats": nats[1]}


def _log_counts(name: str, log: str, counts: dict[str, int]) -> None:
    if name in {"full", "marked"}:
        expected = (
            f"selected={counts['selected']} executed={counts['executed']} "
            "failed=0 skipped=0 errors=0"
        )
        _require(expected in log.splitlines(), f"{name}: integration gate log mismatch")
    else:
        _require(
            re.search(rf"\b{counts['executed']} passed\b", log), f"{name}: pytest log mismatch"
        )


def validate_run(
    receipt: dict[str, Any], outputs: dict[str, bytes]
) -> dict[str, dict[str, dict[str, str]]]:
    _require(receipt.get("schema_version") == RECEIPT_VERSION, "invalid run schema")
    date.fromisoformat(receipt["date_utc"])
    repos = receipt["repositories"]
    _require(set(repos) == {"oracle-trading", "oracle-intel"}, "missing repo identity")
    for repo in repos.values():
        _require(
            all(
                _GIT_SHA.fullmatch(repo.get(key, ""))
                for key in ("git_commit", "git_tree", "head_tree")
            ),
            "invalid git identity",
        )
        _require(repo["source_state"] in {"CLEAN_HEAD", "STAGED_INDEX"}, "unverified source state")
        _require(
            (repo["git_tree"] == repo["head_tree"]) == (repo["source_state"] == "CLEAN_HEAD"),
            "source identity mismatch",
        )
    _require(
        repos["oracle-intel"]["source_state"] == "CLEAN_HEAD", "Intel source must be committed"
    )
    inputs = receipt["inputs"]
    _require(
        len(inputs) >= 5 and all(_SHA.fullmatch(s) for s in inputs.values()),
        "missing frozen inputs",
    )
    _require(set(outputs) == set(ARTIFACTS), "incomplete collected output")
    _require(
        receipt["outputs"] == {name: sha(data) for name, data in outputs.items()},
        "raw output SHA-256 mismatch",
    )
    commands = receipt["commands"]
    _require(
        set(commands) == {*SUITES, "audit", "replay"}
        and all(
            c["exit_code"] == 0
            and isinstance(c["command"], str)
            and _sanitized_command(c["command"])
            for c in commands.values()
        ),
        "missing successful command receipts",
    )
    cases_by_suite = {}
    for suite in SUITES:
        counts, cases = cases_from_junit(outputs[f"{suite}.xml"])
        _require(counts == receipt["counts"][suite], f"{suite}: suite counts mismatch")
        _log_counts(suite, outputs[f"{suite}.log"].decode(), counts)
        _require(
            outputs[f"{suite}.nodeids.txt"] == nodeids_bytes(cases),
            f"{suite}: selected nodeids mismatch",
        )
        cases_by_suite[suite] = cases
    _require(
        cases_by_suite["full"].keys() == cases_by_suite["marked"].keys(),
        "integration selection mismatch",
    )
    _require(
        all(
            cases_by_suite[name].keys() <= cases_by_suite["offline"].keys()
            for name in ("prices", "ablation")
        ),
        "focused tests missing from offline suite",
    )
    env = receipt["environment"]
    _require(env["docker_images"] == IMAGES, "unexpected container image tags")
    for suite in ("full", "marked"):
        _require(
            env["versions"] == docker_versions(outputs[f"{suite}.log"].decode()),
            "container versions mismatch",
        )
    audit = json.loads(outputs["audit.json"])
    rows = audit["acceptance"]["criteria"]
    _require(
        [row["id"] for row in rows] == list(AC_IDS)
        and all(
            row["status"] == "OPEN"
            and row["reviewer"] == REVIEWER
            and row["verified_open_in_matrix"]
            for row in rows
        ),
        "audit must preserve all nine OPEN criteria",
    )
    _require(
        audit["architecture_violations"] == 0
        and audit["intel_contracts"]["match"] is True
        and all(check["exit_code"] == 0 for check in audit["checks"].values())
        and all(
            audit[short]["identity"]
            == {
                "commit": repos[name]["git_commit"],
                "tree": repos[name]["head_tree"],
                "dirty": repos[name]["source_state"] == "STAGED_INDEX",
            }
            for short, name in (("trading", "oracle-trading"), ("intel", "oracle-intel"))
        ),
        "health audit is not green on the declared checkout",
    )
    digest = sha(outputs["replay/replay-1.json"])
    _require(
        outputs["replay/replay-1.json"] == outputs["replay/replay-9999.json"], "replay bytes differ"
    )
    _require(receipt["replay_sha256"] == digest, "replay SHA-256 mismatch")
    _require(
        outputs["replay/outputs.sha256"].decode().splitlines()
        == [f"{digest}  replay-1.json", f"{digest}  replay-9999.json"],
        "replay hash command output mismatch",
    )
    replay = json.loads(outputs["replay/replay-1.json"])
    _require(
        replay["summary"]["period_count"] > 0
        and replay["summary"]["executed_variant_count"] > 0
        and len(replay["observations"]) > 0,
        "empty replay",
    )
    return cases_by_suite


def _node(module: str, name: str, *, integration: bool = True) -> str:
    return f"tests/{'integration' if integration else 'unit'}/{module}.py::{name}"


_E2E = "test_intel_e2e_faults"
_STAGE = "test_intel_stage1_equivalence"
_PAPER = "test_paper_execution_postgres"
_MARKOUT = "test_intel_markout"
_PRICES = "test_intel_intraday_refresh"
_ABLATION = "test_ac07_ablation_harness"
_ROLLBACK = "test_ac09_promotion_rollback"
_RESUME = _node(_ROLLBACK, "test_rollback_pending_unknown_restart_then_clean_resume")
_TAMPER = {
    name: _node(_ROLLBACK, f"test_manifest_tamper_rejected[{name}]")
    for name in ("commit", "tree", "lockfile", "policy", "dataset", "account", "digest")
}
_PAUSED = {
    reason: _node(_ROLLBACK, f"test_dirty_or_invalid_champion_stays_paused[{reason}-{label}]")
    for reason, label in (
        ("unknown", "unresolved_orders"),
        ("drift", "ledger_drift"),
        ("broker_mismatch", "broker_or_ledger_conflict"),
        ("expired", "manifest_invalid"),
        ("runtime", "manifest_invalid"),
        ("approval", "manifest_invalid"),
    )
}
_STAGE_IDS = {
    "control": _node(_STAGE, "test_stage1_unloaded_control"),
    **{
        case: _node(_STAGE, f"test_stage1_equivalence[{case}]")
        for case in ("healthy", "empty", "stale", "poison", "degraded")
    },
}
_DAMAGE = _node(_STAGE, "test_stage1_financial_damage_fails_closed")
_OUTAGE = _node(_STAGE, "test_stage1_nats_outage_does_not_block_paper_cadence")
_YAHOO = _node(_MARKOUT, "test_yahoo_pit_refresh_is_measured_in_study_only", integration=False)

# Each label has an executed assertion/nodeid, not merely a name from the source.
_REQUIRED = {
    "AC-01": {
        "Stessa ricevuta dopo riapertura del servizio, nessun secondo effetto": [
            _node(_PAPER, "test_committed_paper_execution_survives_service_restart")
        ],
        "Collisione senza mutazioni per side, quantity, instrument, source e strategy": [
            _node(_PAPER, f"test_same_key_with_different_payload_has_zero_effects[{field}]")
            for field in ("side", "quantity", "instrument", "source", "strategy")
        ],
        "Chiave indipendente su conti distinti": [
            _node(_PAPER, "test_same_key_is_independent_and_reconciliation_is_account_scoped")
        ],
        "Rollback dopo scritture, prima del commit, e riconciliazione pulita": [
            _node(_PAPER, "test_transaction_rolls_back_if_post_write_reconciliation_fails")
        ],
        "Fault SQL dopo ciascuna scrittura: rollback senza effetti finanziari": [
            _node(_PAPER, f"test_transaction_rolls_back_after_each_paper_write[{step}]")
            for step in ("order", "fill", "cash", "cash-balance", "position", "outbox")
        ],
        "Errore post-commit/pre-risposta: retry ricostruisce la stessa ricevuta": [
            _node(_PAPER, "test_retry_replays_receipt_after_post_commit_fault")
        ],
        "Reader SELECT-only e fail-closed su drift": [
            _node(_PAPER, "test_api_reads_ledger_with_select_only_role_and_fails_closed_on_drift")
        ],
    },
    "AC-02": {
        "Matrice 6 condizioni: stesso ledger e stessi esiti rischio in ordine": list(
            _STAGE_IDS.values()
        ),
        "Conto danneggiato: nessun nuovo ordine; stop del supervisore": [_DAMAGE],
        "Pull NATS bloccata: ciclo PAPER entro il budget": [_OUTAGE],
    },
    "AC-03": {
        "Revisioni 1/2 stesso ID entro 1 s, dedup window 60 s, due record": [
            _node(_E2E, "test_two_revisions_survive_jetstream_dedup")
        ],
        "Rev 3 prima di rev 2: la rev 2 compare solo in audit": [
            _node(_E2E, "test_out_of_order_revision_is_audit_only")
        ],
        "TTL a expiry−1, expiry e expiry+1; timestamp futuro rifiutato": [
            _node(_E2E, "test_expiry_boundary_is_exclusive_to_the_nanosecond"),
            _node(_E2E, "test_future_publication_is_rejected_and_acked"),
        ],
        "Retry dello stesso ID e revisione deduplicato": [
            _node(_E2E, "test_exact_duplicate_has_one_decision_and_clean_ack")
        ],
    },
    "AC-04": {
        "Errore al commit: rollback, nessun ACK, riconsegna e retry": [
            _node(_E2E, "test_database_commit_failure_leaves_unacked_until_redelivery")
        ],
        "Commit già visibile prima dell'ACK fallito; riconsegna e ACK senza nuova riga": [
            _node(_E2E, "test_ack_failure_after_commit_redelivers_without_second_decision")
        ],
        "Poison e chiavi JSON duplicate top-level/nested: quarantena visibile prima di TERM": [
            _node(_E2E, "test_poison_and_duplicate_object_keys_commit_before_term")
        ],
        "Duplicato broker e duplicato durevole, un solo effetto": [
            _node(_E2E, "test_exact_duplicate_has_one_decision_and_clean_ack")
        ],
    },
    "AC-05": {
        "Fixture backfill → Parquet PIT → evaluator: misura study e non executable": [_YAHOO],
        "t0/tn distinti con provenance, fallimento se tn supera il limite": [
            _node(
                _MARKOUT,
                "test_study_and_executable_use_distinct_anchors_and_per_endpoint_provenance",
                integration=False,
            ),
            _node(_MARKOUT, "test_tn_lag_boundary[study-1]", integration=False),
            _node(_MARKOUT, "test_tn_lag_boundary[executable-1]", integration=False),
        ],
        "Prima disponibilità finale conservata, nessun upgrade OHLCV legacy": [
            _node(
                _PRICES,
                "test_refresh_retains_first_final_price_and_does_not_backdate_finality",
                integration=False,
            ),
            _node(
                _PRICES,
                "test_legacy_parquet_is_not_silently_relabelled_or_overwritten",
                integration=False,
            ),
        ],
    },
    "AC-06": {
        "UNMEASURED → null; feed Yahoo non eseguibile; funnel e avvertenza survivorship": [_YAHOO],
        "Denominatori da coorti indipendenti, senza imputare osservati/emessi sconosciuti": [
            _node(_MARKOUT, "test_funnel_uses_only_actual_upstream_cohorts", integration=False),
            _node(
                _MARKOUT,
                "test_legacy_bar_labels_and_wrong_ticker_do_not_replace_missing_prices",
                integration=False,
            ),
        ],
    },
    "AC-07": {
        "CI abbinati per blocco/cluster e stress costi 2×": [
            _node(_ABLATION, name, integration=False)
            for name in (
                "test_overlapping_cluster_ci_matches_seeded_joint_resampling",
                "test_double_cost_overturns_apparent_alpha",
            )
        ],
        "Parità, violazioni hard, potenza e isolamento del registro": [
            _node(_ABLATION, name, integration=False)
            for name in (
                "test_rejects_any_parity_difference[cost_model_2x]",
                "test_single_hard_limit_breach_always_fails[1-stress_2x]",
                "test_inadequate_observation_cannot_pass[power-INSUFFICIENT_PRE_RUN_POWER]",
                "test_seal_id_exclusive_across_alpha_veto_and_ef002[EF-002-alpha]",
            )
        ],
        "Endpoint veto distinti, margine Sharpe e null per misure assenti": [
            _node(_ABLATION, name, integration=False)
            for name in (
                "test_veto_separate_endpoints_and_kind",
                "test_veto_drawdown_gain_does_not_override_sharpe_noninferiority",
                "test_no_observations_are_json_null",
                "test_cli_validates_only_open_drafts",
            )
        ],
    },
    "AC-08": {},
    "AC-09": {
        "Manifest o runtime alterato: avvio negato anche con flag e credenziali fixture": list(
            _TAMPER.values()
        ),
        "Ordini pendenti e incerti, riapertura su nuovo pool, rilascio dopo riconciliazione": [
            _RESUME
        ],
        "Riconciliazione sporca o precedente champion non autorizzato: PAUSED": list(
            _PAUSED.values()
        ),
        "Permessi separati e nessuna scrittura PAPER v1 sul conto della fixture": [
            _node(_ROLLBACK, "test_rollout_roles_are_least_privilege")
        ],
    },
}
_SCOPES = {
    "AC-01": "PAPER_CASH_ONLY__EXTERNAL_BROKER_OPEN",
    "AC-02": "DISPOSABLE_STAGE1__NO_PRODUCTION_LATENCY_CLAIM",
    "AC-03": "DISPOSABLE_WIRE_RECEIPT__INJECTED_DECISION_CLOCK",
    "AC-04": "DISPOSABLE_COMMIT_SETTLEMENT__NO_RETENTION_SOAK",
    "AC-05": "OFFLINE_PRICE_FIXTURE__NOT_MARKET_EVIDENCE",
    "AC-06": "OFFLINE_PRICE_FIXTURE__OBSERVED_BASKET_ONLY",
    "AC-07": "PREREG_DRAFT_AND_SYNTHETIC_HARNESS__NO_HOLDOUT_NO_MARKET_TRIALS",
    "AC-08": "HERMETIC_AND_DISPOSABLE_AND_DUAL_REPLAY__SOAK_NOT_RUN",
    "AC-09": "DISPOSABLE_PENDING_SIMULATOR__NO_EXTERNAL_BROKER",
}
_TITLES = {
    "AC-01": "Cash PAPER operativo e isolamento del ledger",
    "AC-02": "Equivalenza finanziaria Stage 1",
    "AC-03": "Revisioni, ordinamento e tempo di conoscenza",
    "AC-04": "Commit prima di ACK o TERM",
    "AC-05": "Provenance PIT e viste separate",
    "AC-06": "Funnel, assenze e selezione del paniere",
    "AC-07": "Preregistrazioni separate e ablation sintetica",
    "AC-08": "Selezione, esecuzione e determinismo",
    "AC-09": "Manifest immutabile e rollback con ordini in volo",
}
_OPEN = {
    "AC-01": [
        "Broker esterno con esito incerto e riconciliazione prima del reinvio.",
        "La riapertura del servizio in fixture non equivale a un crash del processo operativo "
        "o a perdita di rete del broker.",
    ],
    "AC-02": [
        "Nessuna attestazione per produzione o broker esterni; non c'è qui la prova di un latch "
        "kill-switch persistente e armato manualmente."
    ],
    "AC-03": [
        "Disponibilità PIT delle fonti, latenza rappresentativa per messaggio e replay "
        "delle correzioni dall'archivio oltre retention."
    ],
    "AC-04": [
        "Replay d'archivio oltre retention e soak di backpressure prolungata; non c'è "
        "un log d'appoggio nella transazione corrente."
    ],
    "AC-05": [
        "Feed realmente eseguibile, vintage/quote operativi e preregistrazione del distinto +5m."
    ],
    "AC-06": [
        "Popolazione sorgente indipendente, membership, delisting e corporate action PIT; "
        "survivorship non verificato."
    ],
    "AC-07": [
        "Freeze umano delle due preregistrazioni, dopo review e calibrazione su solo sviluppo.",
        "Acquisizione e pin dell'universo point-in-time (PIT), delle quote, del calendario "
        "e delle corporate action.",
        "Sigilli holdout separati da alpha, veto ed EF-002; custode e apertura singola auditata.",
        "Esecuzione dei trial OOS indipendenti; oggi non ci sono dati o stime di mercato.",
    ],
    "AC-08": [
        "Soak preregistrato con durata, sessioni, minimi e contatori sul percorso trading. "
        "Esecuzioni locali, non attestazione dei job GitHub.",
        "Due processi nello stesso checkout; nessuna prova in due container/worktree distinti.",
    ],
    "AC-09": [
        "Broker esterno reale, incluse riconciliazione autorevole e gestione dei fill parziali.",
        "Procedura operativa live e verifica con fault del broker, non eseguite.",
        "Approvazione umana del manifest operativo e fonte fidata dell'approvazione.",
    ],
}
AC_IDS = tuple(_SCOPES)


def _stage_evidence(cases: dict[str, dict[str, str]]) -> dict[str, Any]:
    matrix = {}
    for name, node in _STAGE_IDS.items():
        p = cases[node]
        for key in ("ac02_ledger_sha256", "ac02_trace_sha256"):
            _require(_SHA.fullmatch(p[key]), f"missing Stage 1 digest: {name}")
        delta = None if name == "control" else int(p["ac02_bridge_only_financial_delta"])
        _require(
            name == "control" or (delta == 0 and p["ac02_stage_condition"] == name),
            "nonzero bridge delta",
        )
        matrix[name] = {
            "ledger_sha256": p["ac02_ledger_sha256"],
            "trace_sha256": p["ac02_trace_sha256"],
            "bridge_only_financial_delta": delta,
        }
    for key in ("ledger_sha256", "trace_sha256"):
        _require(len({row[key] for row in matrix.values()}) == 1, f"Stage 1 {key} divergence")
    damage, outage = cases[_DAMAGE], cases[_OUTAGE]
    _require(
        damage["ac02_financial_delta_after_injected_damage"] == "0"
        and damage["ac02_supervisor_exit"] == "2",
        "fail-closed evidence missing",
    )
    limits = {
        key: float(outage[f"ac02_runner_{key}_s"])
        for key in ("elapsed", "elapsed_budget", "max_gap", "gap_budget", "cadence")
    }
    _require(
        0 < limits["elapsed"] < limits["elapsed_budget"] <= 2
        and 0 < limits["cadence"] <= limits["max_gap"] < limits["gap_budget"] <= 0.7
        and int(outage["ac02_runner_cycles_during_outage"]) == 3,
        "missing bounded outage measurements",
    )
    return {
        "matrix": matrix,
        "damage_delta": 0,
        "supervisor_exit": 2,
        "outage_cycles": 3,
        "outage_seconds": limits,
    }


def _price_evidence(cases: dict[str, dict[str, str]]) -> dict[str, Any]:
    observation = json.loads(cases[_YAHOO]["yahoo_pit_observation"])
    if not isinstance(observation, dict):
        raise ValueError("invalid Yahoo fixture observation")
    _require(
        observation["input_scope"] == "OFFLINE_FIXTURE__NOT_MARKET_EVIDENCE"
        and observation["study_measured"] > 0
        and observation["executable_measured"] == 0
        and observation["executable_absence"] == "non_executable_price_feed"
        and observation["late_tn_absence"] == "tn_lag_exceeded"
        and observation["survivorship_bias_status"] == "UNVERIFIED_OBSERVED_BASKET_ONLY"
        and all(
            observation[f"{view}_funnel"]
            == {
                "observed": None,
                "emitted": None,
                "received": 1,
                "eligible": 1,
                "measurable": measured,
                "measured": measured,
            }
            for view, measured in (("study", 1), ("executable", 0))
        )
        and bool(observation["executable_summary"])
        and all(
            cell[key] is None
            for cell in observation["executable_summary"].values()
            for key in ("gross_mean", "net_mean", "hit_rate", "coverage")
        ),
        "incomplete price observation evidence",
    )
    for endpoint in (observation["study_t0"], observation["study_tn"]):
        _require(
            endpoint["feed"] == "yfinance_intraday"
            and endpoint["executable"] is False
            and endpoint["synthetic"] is False
            and endpoint["is_final"] is True
            and endpoint["price"] > 0
            and endpoint["effective_ns"] <= endpoint["available_at_ns"]
            and all(endpoint[key] for key in ("venue", "venue_track", "calendar", "session_state")),
            "missing endpoint provenance",
        )
    return observation


def _rollback_evidence(cases: dict[str, dict[str, str]]) -> dict[str, Any]:
    result = cases[_RESUME]
    t_block, t_resume = (float(result[key]) for key in ("t_block_ms", "t_safe_resume_ms"))
    _require(0 < t_block < t_resume and math.isfinite(t_resume), "invalid rollback timings")
    no_mutation = ("ledger_rewrites", "duplicate_fills", "duplicate_resubmissions")
    for key in no_mutation:
        _require(result[key] == "0", f"nonzero {key}")
    _require(
        all(cases[node]["manifest_tamper_rejected"] == "True" for node in _TAMPER.values()),
        "missing manifest rejection proof",
    )
    _require(
        all(
            cases[_PAUSED[key]]["paused_on_dirty_reconcile"] == "True"
            for key in ("unknown", "drift", "broker_mismatch")
        ),
        "missing PAUSED proof",
    )
    return {
        "t_block_ms": t_block,
        "t_safe_resume_ms": t_resume,
        **{key: int(result[key]) for key in no_mutation},
        "manifest_tamper_rejected": True,
        "paused_on_dirty_reconcile": True,
    }


def _ablation_evidence(receipt: dict[str, Any], cases: dict[str, dict[str, str]]) -> dict[str, Any]:
    _require(
        all(node.startswith(f"tests/unit/{_ABLATION}.py::") for node in cases),
        "AC-07 targeted run must be synthetic-only",
    )
    return {
        "drafts_sha256": {
            path: receipt["inputs"][f"oracle-trading/{path}"] for path in AC07_DRAFTS.values()
        },
        "draft_status": "DRAFT_NOT_FROZEN",
        "synthetic_harness": {
            "result": "PASS",
            "test_file": f"tests/unit/{_ABLATION}.py",
            **receipt["counts"]["ablation"],
        },
        "market_trials_executed": 0,
        "holdouts_opened": 0,
    }


def package_documents(
    receipt: dict[str, Any], outputs: dict[str, bytes]
) -> dict[str, dict[str, Any]]:
    cases = validate_run(receipt, outputs)
    stage = {suite: _stage_evidence(cases[suite]) for suite in ("full", "marked")}
    prices = _price_evidence(cases["prices"])
    _require(stage["full"]["matrix"] == stage["marked"]["matrix"], "cross-suite Stage 1 divergence")
    _require(
        prices == _price_evidence(cases["offline"]), "cross-suite price observation divergence"
    )
    results = {}
    for criterion in AC_IDS:
        suite_names = (
            ("full", "marked", "offline")
            if criterion == "AC-08"
            else ("prices", "offline")
            if criterion in {"AC-05", "AC-06"}
            else ("ablation", "offline")
            if criterion == "AC-07"
            else ("full", "marked")
        )
        checks = _REQUIRED[criterion]
        for suite in suite_names:
            for required in checks.values():
                _require(
                    set(required) <= cases[suite].keys(),
                    f"{criterion}: missing required nodes in {suite}",
                )
        metrics: dict[str, Any] = {}
        if criterion == "AC-02":
            metrics = stage
        elif criterion in {"AC-05", "AC-06"}:
            metrics = prices
        elif criterion == "AC-07":
            metrics = _ablation_evidence(receipt, cases["ablation"])
        elif criterion == "AC-09":
            proof = {suite: _rollback_evidence(cases[suite]) for suite in suite_names}
            metrics = {**proof["full"], "timing_source": "full", "marked_run": proof["marked"]}
        elif criterion == "AC-08":
            checks = {
                "Selezionati, eseguiti, saltati verificati nelle tre suite": [],
                "Replay: seed 1 / 9999, SHA-256 e byte del JSON canonico identici": [],
                "Audit: parità contratti e zero violazioni architetturali": [],
            }
            metrics = {"replay_sha256": receipt["replay_sha256"], "soak": "NOT_RUN"}
        results[criterion] = {
            "schema_version": PACKAGE_VERSION,
            "criterion": criterion,
            "status": "OPEN",
            "title": _TITLES[criterion],
            "date_utc": receipt["date_utc"],
            "scope": _SCOPES[criterion],
            "repositories": receipt["repositories"],
            "environment": receipt["environment"],
            "commands": {
                label: receipt["commands"][label] for label in (*suite_names, "audit", "replay")
            },
            "counts": {suite: receipt["counts"][suite] for suite in suite_names},
            "inputs_sha256": receipt["inputs"],
            "outputs_sha256": receipt["outputs"],
            "run_receipt_sha256": sha(json_bytes(receipt)),
            "sub_checks": [
                {"observation": label, "nodeids": nodes} for label, nodes in checks.items()
            ],
            "observations": metrics,
            "remaining_open": _OPEN[criterion],
            "outcome": DRAFT
            if criterion == "AC-07"
            else PARTIAL
            if criterion in {"AC-01", "AC-09"}
            else PENDING,
            "reviewer": REVIEWER,
        }
    return results


def render_markdown(doc: dict[str, Any]) -> bytes:
    sections = [
        f"# {doc['criterion']}: {doc['title']}",
        "",
        f"Stato: {doc['status']}",
        f"Scope: `{doc['scope']}`",
        f"Data: {doc['date_utc']} UTC",
        "",
        "Verifica:",
    ]
    sections.extend(
        f"- `{item['command']}` (exit {item['exit_code']})"
        for _, item in sorted(doc["commands"].items())
    )
    sections.append("")
    for name, repo in sorted(doc["repositories"].items()):
        sections.append(
            f"- {name}: commit `{repo['git_commit']}`; tree testato `{repo['git_tree']}`; "
            f"tree di HEAD `{repo['head_tree']}`; `{repo['source_state']}`."
        )
    env = doc["environment"]
    sections.extend(
        [
            "",
            f"Ambiente: `{env['docker_images']['postgres']}` ({env['versions']['postgres']}), "
            f"`{env['docker_images']['nats']}` ({env['versions']['nats']}); DSN usa-e-getta "
            f"(porte loopback effimere, ruoli separati), modalità `{env['mode']}`. "
            "Le verifiche offline non si connettono ai container.",
            "",
            "Input congelati:",
        ]
    )
    sections.extend(
        f"- `{path}` SHA-256 `{digest}`" for path, digest in sorted(doc["inputs_sha256"].items())
    )
    sections.extend(["", "Output (hash sui byte originali, prima della compressione):"])
    sections.extend(
        f"- `{storage_path(path)}` SHA-256 `{digest}`"
        for path, digest in sorted(doc["outputs_sha256"].items())
    )
    sections.extend(
        [
            f"- `run.json` SHA-256 `{doc['run_receipt_sha256']}`",
            "",
            "Selezionati / eseguiti / saltati:",
        ]
    )
    sections.extend(
        f"- {suite}: {n['selected']} / {n['executed']} / {n['skipped']}"
        for suite, n in sorted(doc["counts"].items())
    )
    sections.extend(["", "Sub-check:"])
    for check in doc["sub_checks"]:
        sections.append(f"- {check['observation']}")
        sections.extend(f"  - `{node}`" for node in check["nodeids"])
    if doc["observations"]:
        sections.extend(
            [
                "",
                "Osservazioni quantitative (fixture):",
                "",
                "```json",
                json_bytes(doc["observations"]).decode().rstrip(),
                "```",
            ]
        )
    sections.extend(
        [
            "",
            "Resta OPEN:",
            *(f"- {reason}" for reason in doc["remaining_open"]),
            "",
            f"Esito: {doc['outcome']}",
            f"Revisore: {doc['reviewer']}",
            "",
        ]
    )
    return "\n".join(sections).encode()


def check_packages(root: Path, available: set[str]) -> dict[str, list[dict[str, str]]]:
    """Verify evidence bytes and derived assertions; ignore unversioned/symlink inputs."""
    directory = root / EVIDENCE_DIR
    if any(p.is_symlink() for p in (directory, directory.parent, directory.parent.parent)):
        return {}
    prefix = EVIDENCE_DIR.as_posix() + "/"
    names = {
        "run.json",
        *(storage_path(n) for n in ARTIFACTS),
        *(f"{cid}.{ext}" for cid in AC_IDS for ext in ("json", "md")),
    }
    if not {prefix + n for n in names | {MANIFEST}} <= available:
        return {}
    try:
        files = {name: safe_bytes(directory, name) for name in names}
        _require(
            safe_bytes(directory, MANIFEST) == hash_manifest(files), "evidence manifest mismatch"
        )
        run = files["run.json"]
        receipt = json.loads(run)
        outputs = {}
        for name in ARTIFACTS:
            raw = files[storage_path(name)]
            # Limit decompression for untrusted checked-in evidence.
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as source:
                outputs[name] = source.read(16_000_001)
            _require(len(outputs[name]) <= 16_000_000, "oversize collected output")
        docs = package_documents(receipt, outputs)
        _require(run == json_bytes(receipt), "noncanonical run receipt")
    except (OSError, EOFError, TypeError, ValueError, KeyError, ET.ParseError, AttributeError):
        return {}
    result = {}
    for criterion, doc in docs.items():
        if criterion == "AC-07":
            try:
                versioned_drafts = tracked(root, Path("docs/research/prereg"))
                if any(
                    path not in versioned_drafts or sha(safe_bytes(root, path)) != digest
                    for path, digest in doc["observations"]["drafts_sha256"].items()
                ):
                    continue
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
        paths = [f"{criterion}.{ext}" for ext in ("json", "md")]
        actual = [files[p] for p in paths]
        if actual == [json_bytes(doc), render_markdown(doc)]:
            result[criterion] = [
                {"path": prefix + p, "sha256": sha(data)}
                for p, data in zip(paths, actual, strict=True)
            ]
    return result


def manual_review(
    root: Path, criterion: str, digest: str, paths: set[str]
) -> dict[str, str] | None:
    path = (EVIDENCE_DIR / f"{criterion}.review.json").as_posix()
    if path not in paths:
        return None
    try:
        document = json.loads(safe_bytes(root, path))
        reviewer = document["reviewer"]
        if (
            document["evidence_sha256"] != digest
            or document["status"] != "SIGNED_OFF"
            or not isinstance(reviewer, str)
            or not reviewer.strip()
            or reviewer == REVIEWER
        ):
            return None
        date.fromisoformat(document["date_utc"])
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return {"path": path, "reviewer": reviewer, "date_utc": document["date_utc"]}
