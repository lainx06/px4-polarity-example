## One missing hardware fact: UNKNOWN → PROVEN → VIOLATED on a Pixhawk 6X macro

A small public example of checking firmware against a stated hardware fact, using CBMC.

**The code.** In PX4 (`e48509bc`), `boards/px4/fmu-v6x/src/board_config.h`:

```c
#define GPIO_VDD_5V_HIPOWER_nOC         /* PF13 */ (GPIO_INPUT |GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)
#define BOARD_ADC_HIPOWER_5V_OC (!px4_arch_gpioread(GPIO_VDD_5V_HIPOWER_nOC))
```

Is `BOARD_ADC_HIPOWER_5V_OC` true exactly when the high-power 5 V switch reports a fault? That depends on the
electrical polarity of PF13, which the file does not state. Only the name and the `!` hint at it.

**The check.** A small offline script reads both lines verbatim and a short YAML file of hardware facts for the
signal. If the YAML gives no `active_level`, gives it without a source, or does not state (with a source) that the
signal has an external pull-up, it stops before CBMC with UNKNOWN. Otherwise it generates a CBMC harness in which the
pin level is nondeterministic (0 or 1) and asserts two things: if the pin is at the stated fault level, the macro
reports a fault (catches missed faults); and if the macro reports a fault, the pin is at the stated fault level
(catches false alarms). It also checks that the pin macro defines PF13 as `GPIO_INPUT|GPIO_FLOAT` (whether `PX4_GPIO_INIT_LIST` applies it at boot or later code reconfigures it was not checked).
The script never infers polarity from names such as `_nOC` or from the `!`.

| Run | Facts file | Code | Result |
|---|---|---|---|
| 1 | pin PF13, no polarity | unmodified | **UNKNOWN**: missing hardware fact: electrical polarity of VDD_5V_HIPOWER_nOC (PF13) |
| 2 | `active_level: low`, with sources | unmodified | **PROVEN** (this macro, under the listed assumptions) |
| 3 | same as run 2 | `!` removed | **VIOLATED** both ways: missed fault (PF13 = 0, read = 0, macro = 0) and false alarm (PF13 = 1, read = 1, macro = 1) |
| 4 | `active_level: high` (deliberately wrong, control) | unmodified | **VIOLATED** both ways: PF13 = 1, macro = 0; PF13 = 0, macro = 1 |
| 5 | as run 2, but no source for `active_level` | unmodified | **UNKNOWN**: unsourced hardware fact |
| 6 | as run 2, but no external pull-up fact | unmodified | **UNKNOWN**: missing hardware fact: external pull-up |

Run 4 shows that the verdict follows the stated fact, not the code alone.

From `runs-v3/run1/report.txt` (the UNKNOWN reason):

```
VERDICT: UNKNOWN
  reason: missing hardware fact: electrical polarity of VDD_5V_HIPOWER_nOC (PF13)
  no verification pass ran (only cbmc --version): the fact gate stops before CBMC.
```

From `runs-v3/run3/report.txt` (the two VIOLATED traces):

```
A02-P1a FAILURE (trace from the property pass):
  PF13 level = 0 (fault level), px4_arch_gpioread returned 0, BOARD_ADC_HIPOWER_5V_OC = 0 (no fault reported)
A02-P1b FAILURE (trace from the property pass):
  PF13 level = 1 (not the fault level), px4_arch_gpioread returned 1, BOARD_ADC_HIPOWER_5V_OC = 1 (fault reported)
```

**Where "active low" comes from.**
- DS-012 (Pixhawk Autopilot v6X Standard) p.20 maps `VDD_5V_HIPOWER_nOC` to PF13. It gives no polarity.
- DS-010 (Pixhawk Autopilot Bus Standard, rev 0.7.0) p.17 has a baseboard design example: BQ24315 FAULT (pin 4,
  overbar), a 47K pull-up to FMU_VDD_3V3, and a 47K series resistor to `VDD_5V_HIPOWER_nOC`.
- TI's BQ24315 datasheet (SLUS817A) p.12: "The FAULT pin is an active-low open-drain output."

**What this does not show.**
- The macro is one line; a truth table gives the same answer. The point is the evidence chain, not solver power.
- The polarity source is a design example. DS-010 says its examples are not part of the formal specification. It is not
  revision-matched to any Holybro Pixhawk 6X board, and I did not find a public revision-matched schematic.
- In the DS-010 circuit, FAULT low means input over-voltage, input over-current or thermal shutdown, not only
  over-current. Battery over-voltage cannot be signalled in that circuit (VBAT is tied to ground, which disables
  that check). With the switch disabled (CE high), FAULT
  is not driven and the macro reads "no fault".
- The pull-up rail (FMU_VDD_3V3) must be powered for the no-fault level to read high.
- A sampled pin level does not show that firmware catches a real over-current: the part only signals one that lasts
  longer than its blanking time (176 µs typical) and then holds FAULT low for its recovery time (64 ms typical) before
  retrying (TI SLUS817A p.3, p.12). Whether the firmware samples often enough was not checked.
- The checker checks that each hardware fact has a source, not that the source supports it.
- The code that uses the macro (`src/drivers/adc/board_adc/ADC.cpp:300`) was not checked.
- `px4_arch_gpioread` → `stm32_gpioread` is modelled from its NuttX source (`ddeffa14`), not verified.

## Assumptions (for the PROVEN verdict)

- `px4_arch_gpioread` returns the pin level (1 for high, 0 for low). This is modelled from NuttX `stm32_gpioread` at
  `ddeffa14`; the NuttX code itself is not verified.
- There is no inverting stage between the U11 FAULT pin and PF13, per the DS-010 design example.
- The pull-up rail `FMU_VDD_3V3` is powered.
- The switch is enabled (CE low).

Checked fact: the pin macro defines PF13 as `GPIO_INPUT|GPIO_FLOAT` (whether `PX4_GPIO_INIT_LIST` applies it at boot or later code reconfigures it was not checked).

## Files and how to reproduce

```
README.md          this file
LICENSE            MIT, for the scripts
reproduce.sh       downloads the PX4 header, checks its hash, runs the tests and the six runs
check/             a02check.py (fact gate, CBMC driver, verdict), gen_harness.py, property.c, test_a02check.py
inputs/            five fact files (run 3 reuses the run 2 file), board_config.ref.txt, board_config.variant-no-bang.diff
runs-v3/           per run: report.txt; harness.c and the two CBMC logs for the runs that reached CBMC
```

Requirements: python3, PyYAML, cbmc 5.95.1 (versions used: Python 3.12.3, PyYAML 6.0.1). `./reproduce.sh` needs
network access once, to fetch `board_config.h` from `raw.githubusercontent.com` at PX4 commit
`e48509bc6a51e23b3830d41aa9b407568e816791`. It checks the file's sha256
(`63b29b5f400fd1ed4e79dc2c62adad84f366f6693293e9e1e82fddd774bd59f2`), builds the no-bang variant with `patch`
(sha256 `2fceea05616a0660cba5645e7fc780d2e33b61ecfc09b7699b60c42ade8f7198`), runs the unit tests and the six runs
into `reproduced/`, prints the six verdicts and compares the reports and harnesses with `runs-v3/`. The checker
itself is offline.

The PX4 header and the PDFs are not copied here. The PDFs the facts come from:

| Document | Where | Revision | sha256 |
|---|---|---|---|
| DS-010 Pixhawk Autopilot Bus Standard | https://github.com/pixhawk/Pixhawk-Standards/blob/a97a915bfb6e20d6c8a41a86c5673350a3e51ceb/DS-010%20Pixhawk%20Autopilot%20Bus%20Standard.pdf | 0.7.0 | `8fc3883e1aeade93efd15de1d2f9c3e75d3609eee9bd2ed279621ede4eb538cf` |
| DS-012 Pixhawk Autopilot v6X Standard | https://github.com/pixhawk/Pixhawk-Standards/blob/a97a915bfb6e20d6c8a41a86c5673350a3e51ceb/DS-012%20Pixhawk%20Autopilot%20v6X%20Standard.pdf | 0.4.0 (12/08/2022) | `a434add2e261b9c1de04218abcfd6606f48566c372cd596d9daba98c16791387` |
| TI bq24313/bq24315 datasheet | https://www.ti.com/lit/ds/symlink/bq24315.pdf | SLUS817A (revised November 2008) | `a4ecae64eb31413ab74598eafa4c3f26fb1d542f907f184c17568281146ec100` |

The PX4 lines quoted above are from PX4 (BSD-3-Clause). The scripts are MIT-licensed (see `LICENSE`).

## Publication copy

The scripts and fact files were edited for publication. The edits are comments only: `check/gen_harness.py` and
`check/a02check.py` lost a sentence that named the author's private project, and the run 2, 5 and 6 fact files had one
comment line reworded. Their sha256 values therefore differ from the author's private evidence copies, and the reports
cite the new values. The runs in `runs-v3/` were regenerated by the repository owner from these exact files with
`reproduce.sh`, giving the same six verdicts and the same traces as the earlier runs. Only hashes and CBMC timing lines
differ from those. The `reproduced/runN` paths inside `runs-v3/all-runs-stdout.txt` and the CBMC logs are left as run.

sha256 of every file in `check/` and `inputs/`:

| File | sha256 |
|---|---|
| `check/a02check.py` | `e838e1d6e7e0669f693d936ea5ee520f12b84ad6c6b1fd2d637d12c4296d08ed` |
| `check/gen_harness.py` | `669b63c5a76e66a4b24ecc773b7f0abfb00d37db9179543d6cec47d8b2986b98` |
| `check/property.c` | `a58d77683bb79999442d3a26dc4d4d2a0dcf9343bd35329f18321b02d3657ee9` |
| `check/test_a02check.py` | `b06fcf6a8989a7567e8928809c76434a18bd5bb5bddf010a23af1ef6bd23971a` |
| `inputs/board_config.ref.txt` | `b3cd36549ffbb4f9506a23df9147287208edf8205b55627b79ceea7deb5e529a` |
| `inputs/board_config.variant-no-bang.diff` | `97e1693fd04924760b9eac428103b101e9dba5978507675d00649df59b2debe2` |
| `inputs/sidecar-run1-no-polarity.yaml` | `d23e055330340a3891916ac221920fb28a8ce8774a0d4af36afe8304bea2f33f` |
| `inputs/sidecar-run2-active-low.yaml` | `0fe477e3a3ca14e0c8c46ea5a6415eff5dc9867622b34d5902b14186557822ea` |
| `inputs/sidecar-run4-COUNTERFACTUAL-active-high.yaml` | `5f5029f9928ffa2ed796dc7c28fa0832adfe26f3a8aeed1f110a7b278e839a57` |
| `inputs/sidecar-run5-unsourced-level.yaml` | `360dfb9872af983b184650ac57e61a807dc35f0a620a571b60ae84c0a4b5049c` |
| `inputs/sidecar-run6-no-pull-fact.yaml` | `0ef09f43855ae15b75c6d67f1f84ab750c72cf2a249ad0ca0f74c740a08d781c` |
