# VACASK backend (experimental)

Backend `vacask` (domain `sim`) implements `sim.run` through the VACASK circuit simulator
(Verilog-A/OSDI models, Spectre-like input). **Phase 2, experimental, pinned to VACASK 0.3.4**
with the IHP SG13G2 model overlay `f658ac22`. VACASK is AGPL-licensed: AICDO only runs it as a
subprocess and copies none of its code.

## Capabilities

`sim.run` with `analyses = [op, dc, ac, tran]`, `corners = true`, `measures = true` with
`measure_engine = "aicdo"` (AICDO evaluates them, see "Measurements"), `variants = true`.

| Supported | Rejected with an explanation (`ok = false`, nothing is run) |
|---|---|
| op, dc sweep, ac, tran | raw `control` text, option `rawfile`, an invalid `variants` entry |
| `measures` (evaluated by AICDO from the results), `variants` (`alter` + analysis) | |
| sources V/I: dc, ac magnitude, `pulse`, `sin`, `pwl`, `exp` | any other waveform (`sffm`, `am`, ...), an AC phase on a netlist source card |
| elements R, C, L, VCVS (`E`) | M, D, Q, J, K, B, G, F, H, S, T cards; R/C cards with a model or extra parameters (`m`, `ic`, `tc1`) |
| netlist: `.subckt`/`.ends` (nested), X instances, `.param` | `.include`, `.lib`, `.model`, `.global`, `.options`, `.ic`, ... in the netlist |
| `save`: `name`, `v(node)`, `i(source)`, hierarchical `v(x1.n1)` | `vdb(...)`, `@dev[param]`, expressions |
| options: any VACASK option (`reltol`, `tran_method`, ...), `temperature` | |

Nothing is dropped silently and there is no fallback to another simulator: a request outside
this list fails with the reason. A measure outside the evaluator's vocabulary fails only that
measure (value `failed` and a message). The router's "first capable backend" fallback still lists `vacask` for
`sim.run`; select it explicitly (`backend="vacask"`) for runs that need it. PDKs: only
descriptors with a `sim.vacask` setup (`ihp-sg13g2`: LV/HV MOS, resistors, `cap_cmim`; no HBT,
MOSCAP, cap_cmom, noise or HB).

## Setup

VACASK 0.3.4: <https://fides.fe.uni-lj.si/vacask/download/> (Linux x86-64 tarball, sha256
`780949fc75181d5839cc8c8091e05c2ca2e70a73c9f920e88553228061c44027`); install notes in
`~/Workspace/tools/vacask/INSTALL.md`. The tarball needs a system `libopenblas`; the local
install keeps one next to the binary and starts VACASK through the wrapper
`~/Workspace/tools/vacask/bin/vacask` (sets `LD_LIBRARY_PATH`).

Configuration (`[backends.vacask]`):

| Key | Meaning |
|---|---|
| `binary` | VACASK executable; default `PATH`, then `~/Workspace/tools/vacask/bin/vacask` |
| `timeout` | seconds per run |
| `model_roots` | table `<pdk name> = <converted model root>` (see below) |
| `model_root` | the same for any PDK without a `model_roots` entry |
| `unpinned` | `true` runs a VACASK other than 0.3.4 (the probe otherwise reports it unavailable) |

```toml
[backends.vacask]
model_roots = { ihp-sg13g2 = "~/Workspace/tools/vacask/pdks/ihp-sg13g2/f658ac22/ihp-sg13g2" }
```

## Default overlay location

With no `model_roots.<pdk>` / `model_root`, the backend looks under
`~/Workspace/tools/vacask/pdks/<pdk>/` (the descriptor's `overlay_search`). Each subdirectory is a
converted revision (e.g. `f658ac22/`) and its overlay root is `<rev>/<pdk>/`; it counts only if
`libs.tech/vacask/models` exists there. Exactly one such revision is used. None: the run fails
with the "set `model_roots.<pdk>`" error. Several: it fails listing the candidates and asking you
to set `model_roots.<pdk>`; one is never picked silently. An explicit setting always wins. Which
root was used and where it came from (`config` or `default location`) is the first line of
`vacask.log` (`# aicdo: vacask model overlay <root> (from ...)`), is repeated in the messages of a
failed run, and shows in the readiness "Device models" detail.

## Converted models: the overlay mechanism

VACASK cannot read the PDK's ngspice libraries. They are converted (and the PSP103/R3/MOSVAR
Verilog-A models compiled to OSDI) **outside** the PDK checkout, into an overlay directory with
the layout of the PDK (`libs.tech/vacask/models`, `libs.tech/vacask/osdi`, ...). The
shared PDK is never patched.

Generic design (no backend-name code in core):

- `SimSetup` (PDK descriptor `sim.<simulator>`) has three fields for it: `overlay: true` (the
  setup's paths hang off a converted-model root that the backend's config supplies, not off
  `pdk_root`), `include_dirs` (search path for relative includes) and `module_dirs` (search path
  for compiled modules). `PdkDescriptor.sim_libs(simulator, corner, root)` resolves libraries
  against that root; `aicdo.pdks.overlay_root(settings, pdk)` reads it from
  `model_roots.<pdk>` or `model_root`; `aicdo.pdks.resolve_overlay(settings, desc, simulator)`
  adds the `overlay_search` default location (see above).
- The backend writes `vacask.toml` into the run directory with the search paths (no
  `PDK_ROOT`/`PDK` environment variables) and starts `vacask --extra-tomlfile vacask.toml deck.sim`.
- When the PDK has an overlay setup and no root is configured the run fails with
  `PDK ihp-sg13g2 needs converted VACASK models: set [backends.vacask] model_roots.ihp-sg13g2 ...`;
  a configured root that lacks the libraries fails with the missing file and
  "is not a converted overlay". The web readiness check ("Device models") uses the same setting.

Making the IHP overlay (done once; see `~/Workspace/tools/vacask/INSTALL.md`): copy
`libs.tech/{ngspice,verilog-a,xschem}` and the stdcell/IO spice views of the PDK checkout to
`~/Workspace/tools/vacask/pdks/ihp-sg13g2/<rev>/ihp-sg13g2/` and run VACASK's own converter
`sg13g2tovc.py` on the copy (it writes into the PDK tree it is given). The overlay in use was made
from IHP-Open-PDK `f658ac22` (2026-11-06).

**Upstream converter mismatch** (VACASK 0.3.4 `lib/vacask/python/sg13g2tovc.py`): its list of
files to convert still names `resistors_mod_mismatch.lib` and `sg13g2_hbt_mod_mismatch.lib`,
which this PDK revision removed, so the script cannot run against it as it is. The overlay is
made by `convert_overlay.py`, which runs the bundled converter's own code with those two entries
dropped from its list. PDK files that are not in the converter's list (MOSCAP, `cap_cmomi`,
`cap_cmomf`) are not converted, hence not available. Report upstream.

## The deck (`deck.sim`)

Emitted from aicdo's netlist IR, in order: title; `include "<lib>" section=<corner section>`
per PDK library and `include` per plain PDK file; `load`/`model` lines for the built-in devices
used (`resistor`, `capacitor`, `inductor`, `vsource`, `isource`, `vcvs`); the netlist (root
`.param`, devices, nested `subckt ... ends`); `xdut (<ports>) <top>` when `top` is a subcircuit;
the request's sources and elements; a `control` block. Details:

- Identifiers are lower-cased (SPICE is case-insensitive, VACASK is not), so result names match
  ngspice's. Names that are not plain identifiers or are VACASK keywords are single-quoted.
- **Numbers**: SPICE suffixes are case-insensitive, VACASK's are not (`M` is mega, lowercase
  `g` and `t` do not exist). Every scaled number is therefore written as a plain float
  (`1M` = 0.001, `1meg` = 1000000, `10n` = 1e-08), also inside `{expressions}`.
- Source instances are `v<name>` / `i<name>` (as ngspice's `V<name>`); elements `c|r|l|e<name>`.
- `pulse(v1 v2 td tr tf pw per)`: rise or fall time 0 or absent means TSTEP as in SPICE (VACASK
  needs rise > 0 and reads fall = 0 as "no fall"). `sin(vo va freq td theta phase)`, `pwl`,
  `exp` (td2 becomes VACASK's duration td2 - td1).
- A source with `dc` and a waveform: VACASK takes the waveform value at t=0 for the operating
  point and ignores `dc` (it is only the DC level of a source without a waveform). The result
  carries a message when `dc` differs from the waveform's t=0 value. A dc sweep of a source that
  has a waveform is rejected for the same reason.
- `dc` sweep `.dc src start stop step` becomes `sweep dcsweep instance="v<src>" parameter="dc"
  from=.. to=.. mode="lin" points=N` around an `op` analysis, `N = floor((stop - start) / step)`:
  VACASK's stepped sweep loses the end point to floating-point round-off (0 to 1.2 by 0.1 gave
  12 points instead of 13). Steps may be negative. The dataset axis is `v(v-sweep)` (`i(i-sweep)`
  for a current source), as in ngspice.
- `ac`: `dec`/`oct` as given (points per decade/octave); `lin` N total points = `points = N - 1`
  intervals.
- `tran`: `.tran TSTEP TSTOP TSTART [uic]` becomes `stop`, `start`, `icmode="uic"` and
  `step = maxstep = min(TSTEP, (TSTOP - TSTART) / 50)`, ngspice's rule for the internal step
  limit. TSTEP is thus an upper bound on the integration step, **not** an output grid: VACASK
  writes every accepted step (ngspice interpolates onto the TSTEP grid), so a transient has at
  least TSTOP/TSTEP points and uneven spacing.
- `save` is written per analysis (`v(..)`/`i(..)` for op, dc, tran; `dv(..)`/`di(..)` for ac).
  A requested vector missing from the results fails the run.
- Options: `options rawfile="ascii"`, then the request's options and `temp`.

## Results

ASCII raw files (`an<i>_<type>.raw`, one per analysis) are read with
`aicdo.sim.parse_ascii_raw`; `backends/vacask/output.py` normalizes them to the conventions of
the other simulators and builds `Dataset`s for `build_result`:

- nodes `out` become `v(out)`, branch flows `vin:flow(br)` become `i(vin)` (same sign as
  ngspice's `i(vin)`: negative while the source delivers current); hierarchy `xdut:mid` becomes
  `v(xdut.mid)` and counts as internal for the preview; other device flows become
  `i(x1.m1#noii)`;
- a VACASK dc sweep plot is named "Operating Point" like a real op plot, so the analysis kind
  comes from the request, not the plot name (`dataset_from_plot` would flatten the sweep);
- ac vectors are complex (shown as `vdb(x)`/`vp(x)`), the axis is `frequency`; tran `time`;
- `op`: x label `op`, one point.

A missing or truncated raw file, a plot without the expected axis, an operating point with more
than one point, or a missing requested vector fails the run (`ok = false`) with the reason and
VACASK's diagnostics (log `vacask.log`, parsed without the banner).

## Measured agreement

IHP SG13G2, `tests/integration/test_vacask.py` (op, VACASK 0.3.4 against ngspice 45.2 on the
same netlist, corners tt/ss/ff): LV NMOS, LV PMOS and `rppd` currents agree to 1e-15 relative,
HV NMOS to 3e-8. `cap_cmim` (10 x 10 um): 152 fF; AC magnitude within 2e-8 dB of ngspice.
Inverter VTC (dc) within 0.9 mV of ngspice over 1.2 V (Newton tolerances in the steep region),
small-signal gain at the switching point 23.0864 against 23.0869 dB. RC (1 k, 1 u): AC within
1.4e-14 dB of the transfer function, tran step response within 3e-6 V.

## Tests

`tests/unit/test_vacask.py`, `tests/unit/test_measure.py` and `tests/unit/test_sim_variants.py` (golden deck, rejections, raw normalization from fixtures generated
with VACASK in `tests/fixtures/vacask/`, probe and run handling with fake binaries) runs in
`make test`. `tests/integration/test_vacask.py` is marked `requires_vacask` (excluded from
`make test`) and skips explicitly when VACASK or the overlay is missing; the cross-simulator
checks also need ngspice and the IHP PDK.

## Measurements

VACASK has no `.meas`. The backend declares `measure_engine = "aicdo"` and AICDO evaluates
`SimRequest.measures` from the full-resolution datasets with `aicdo.sim.measure` (the same
evaluator any backend can opt into; vocabulary and semantics in `docs/architecture.md`,
"Measurement evaluation"). VACASK's transient points are uneven (every accepted step), so
crossings and `FIND ... AT` interpolate linearly. Measures are evaluated before the preview
decimation, so a 400-point preview never changes a value.

## Variants (CMRR, PSRR)

`SimRequest.variants` become VACASK `alter instance("v<src>") mag=<v>` (AC magnitude) or `dc=<v>`
commands between analyses; each variant analysis is its own VACASK analysis with its own raw file
(`an<k>_<type>.raw`) and a dataset labelled with the variant name. Only the changes against the
state of the previous run are emitted, and overrides are relative to the base request. The
variant analyses run after the base analyses.

## Testbench classes

All testbench classes (`op`, `dc`, `ac`, `tran`, `inv_vtc`, `inv_tran`, `amp_open` (single-ended
or differential input/output, DC servo, CMRR/PSRR), `amp_buffer`, `mirror_iv`, `comparator`,
`osc_freq`) run on IHP SG13G2 LV/HV MOS and passives, and
`tests/integration/test_vacask_testbenches.py` compares every metric with ngspice's. One VACASK
specific point: a whole number of 2^31 or more (a 1 TF DC-servo capacitor, `1T`) is written as a
real (`1000000000000.0`): VACASK reads a digits-only literal as a 32-bit integer and rejects the
value as out of bounds.

Metric agreement with ngspice 45.2 on the suggested IHP examples (1.2 V): AC and DC metrics
(gain, UGBW, phase margin, CMRR, PSRR, VTC thresholds, mirror currents, `vout_cm`) agree to
better than 4e-6 relative (phases near 0 to 1e-6 absolute); transient timing metrics (tpd,
rise/fall, comparator delay, oscillator period) to 0.6 % (step control); `vout_final` of the
comparator to 0.5 mV. The per-metric tolerances and their reasons are in the test.

## Not supported

Noise, harmonic balance, SKY130 (BSIM4 binning is unqualified), HBT/VBIC, MOSCAP, cap_cmom,
M cards, `.include`/`.model` in netlists, the `AVG`/`RMS`/`INTEG` measures and raw `control`
text.
