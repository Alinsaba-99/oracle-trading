# Crew Workers — Project Mapping Tools

Worker specializzati per analizzare diverse dimensioni del progetto Oracle.
Ogni worker è uno script Python indipendente che produce output strutturato.

## Worker disponibili

| Worker | Funzione |
|---|---|
| `crew-pkgmap` | Mappa la struttura package Python: init exports, file count, moduli |
| `crew-depmap` | Analizza il grafo delle import tra package (trova violazioni clean arch) |
| `crew-contracts` | Trova tutti i contract Pydantic/dataclass/typing nel codebase |
| `crew-untracked` | Analizza i file untracked/new: struttura e contenuto |
| `crew-safety` | Mappa il safety control plane: risk, OMS, ledger, execution paths |
| `crew-gates` | Verifica evidenza gate dal codice (G0-G9) |
| `crew-tests` | Mappa struttura test, coverage gaps, categorie |

## Utilizzo

```bash
# Tutti i worker
cd /home/alin/_repos/oracle-trading
python archive/research-scripts/crew/crew-pkgmap
python archive/research-scripts/crew/crew-depmap
python archive/research-scripts/crew/crew-contracts
python archive/research-scripts/crew/crew-untracked
python archive/research-scripts/crew/crew-safety
python archive/research-scripts/crew/crew-gates
python archive/research-scripts/crew/crew-tests

# Worker specifico con filtro
python archive/research-scripts/crew/crew-depmap --package agents
python archive/research-scripts/crew/crew-contracts --domain-only
python archive/research-scripts/crew/crew-untracked --summary
python archive/research-scripts/crew/crew-safety --bypass
```
