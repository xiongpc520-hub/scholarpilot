# ScholarPilot

A study-plan repair agent for students. A course notification moves a deadline;
ScholarPilot decides whether the change is supported by the notification, repairs
the plan deterministically, verifies the result against the hard constraints, and
shows the student what the repair costs before anything is confirmed.

The model only proposes a structured change with quotes. Everything that decides
whether the change may be applied is plain code.

## Requirements

- Python 3.12 locally
- Python 3.12 on Streamlit Community Cloud as well: pick it in the deploy
  panel under **Advanced settings → Python version**. There is no `runtime.txt`
  in this repository.

## Setup

```bash
py -3.12 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pip check
```

## Run the prototype

```bash
.venv/Scripts/python -m streamlit run app.py
```

The page offers three synthetic scenarios. The extraction shown for each one is a
**preset extraction** written by hand, not a live model call; validation,
scheduling and verification run on every interaction. Free-time windows can be
switched off or shortened in the sidebar, and the repair is recomputed
immediately.

## Run the tests

```bash
.venv/Scripts/python tests/test_repair.py
.venv/Scripts/python tests/test_app.py
```

`tests/test_repair.py` uses the standard library only (`unittest`). `tests/test_app.py`
drives `app.py` through Streamlit's `AppTest`.

## Run the offline evaluation

```bash
.venv/Scripts/python eval/run_eval.py
```

`eval/cases.json` holds 24 synthetic cases that are separate from the three demo
scenarios. The runner writes `evidence/eval_results.csv` and prints one line per
required check. The model column stays `not_run`.

```bash
.venv/Scripts/python eval/run_rule_gap.py
```

`eval/rule_gap_cases.json` holds six further cases, sealed separately and outside
every denominator. They locate where a fixed-rule extraction and the evidence gate
diverge; the runner only records measurements and never returns a pass or fail.

## Live model mode

Not available yet. `core/extractor.py` is not part of this build, so there is no
switch between offline and live extraction. When the live extractor is added, the
model id, prompt version and run log must be recorded with every call.

## Known boundaries

These are deliberate limits of this version, all of them on the safe side (the
system abstains or rejects rather than confirming something wrong):

- Sentences are split on `.`, `!` and `?`. An abbreviation inside a sentence can
  therefore move a cue into a different sentence: "… brought forward, per Dr. Tan,
  to 10 December 2026, 23:59 MYT" returns `clarify` because the date no longer
  shares a sentence with the cue.
- A quote that occurs more than once in the notification cannot be located, so the
  extraction is rejected.
- Relative dates ("this Friday") and dates without a stated timezone return
  `clarify`.
- Only a deadline moved earlier is handled; an extension is rejected.

## Layout

| Path | Purpose |
|---|---|
| `algorithms/scheduler.py` | Fixed 30-minute slots, earliest-deadline-first, single ordered scan |
| `core/engine.py` | Evidence gate, date-role parsing, repair, independent verifier, slack report |
| `data/demo_cases.json` | Three synthetic scenarios with preset extractions |
| `tests/test_repair.py` | Acceptance and gate regression tests |
| `tests/test_app.py` | Confirmation-state regression tests through AppTest |
| `eval/cases.json` | 24 synthetic evaluation cases |
| `eval/run_eval.py` | Offline evaluation and the two baselines |
| `evidence/eval_results.csv` | Result of the last evaluation run |
| `eval/rule_gap_cases.json` | Six sealed diagnostic cases, outside every denominator |
| `eval/run_rule_gap.py` | Diagnostic run for those six cases |
| `evidence/rule_gap_results.csv` | Result of the last diagnostic run |
| `app.py` | Streamlit prototype |
| `evidence/screenshots/` | Renders of the three branches, a free-time change and the confirmation states |

## Data

Every scenario, plan and notification in this repository is synthetic. No
personal, non-public or confidential information is used, collected or stored.
