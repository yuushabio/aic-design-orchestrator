# Xyce backend

Backend `xyce` (domain `sim`) implements `sim.run` like the [ngspice](ngspice.md) backend and
reuses the shared `aicdo.sim` helpers (cards, `Dataset`, `build_result`, measure parsing).
Differences come from Xyce itself.

## Setup

Building Xyce and the plugin: [../install.md](../install.md#xyce).

- Binary: setting `binary`, then `$AICDO_XYCE_BIN`, then `PATH` (`Xyce`), then
  `~/Workspace/tools/xyce/install-plugin/bin/Xyce`. Tested with Xyce 7.10.0. No environment
  variables are needed.
- Settings: `binary`, `timeout` (seconds), `plugins` (list).
- Plugins: the IHP MOS models (PSP103) are Verilog-A and need the Xyce plugin
  `~/Workspace/tools/xyce/plugins/libXyce_Plugin_PSP103_VA.so`, passed as
  `Xyce -plugin <so> deck.cir`. The plugin list is the PDK's `sim.xyce.plugins` (generic field,
  resolved against `pdk_root`, absolute paths allowed; empty for `ihp-sg13g2` because the
  plugin is not part of the PDK) plus the backend setting `plugins` (relative paths resolve
  against the project root). When the setting is absent and the PDK has a `xyce` section, the
  default plugin above is used if the file exists; `plugins = []` disables it.

## One Xyce run per analysis

Xyce accepts one analysis type per netlist (and `.print` must match it), so each analysis gets
its own deck in the run dir, run one after another: `<i>_<type>.cir`, output `<i>_<type>.csv`,
log `xyce_<i>_<type>.log` (all logs concatenated into `xyce.log`). The first deck is the
`spice` artifact, the others are added as further `spice` artifacts. A request variant adds one
deck per variant analysis (`<variant>_<k>_<type>.cir`) whose source cards carry the overridden
`dc`/`ac`, with the `.meas` cards of the measures that read that variant; PARAM measures over
several runs are computed by AICDO from the values the runs printed.

Deck contents: title; `.lib <file> <section>` per PDK library (corner as in ngspice) and PDK
`.include`s; `.include <netlist>`; `Xdut` instance of `top`; sources; options; the `.print`;
the analysis; the `.meas` cards of that analysis; the raw `control` text; `.end`.

- Temperature: `.options device temp=<T>` (`.temp` only produces a warning in Xyce).
- `request.options`: `key` becomes `.options device key=value`; a dotted key `pkg.name` becomes
  `.options pkg name=value` (e.g. `timeint.reltol`, `nonlin.maxstep`).
- `.op`: run as `.op` with a `.print dc` (Xyce rejects `.print op` with CSV output).
- `.dc`: the sweep source is printed explicitly as the first column (Xyce omits it from CSV
  otherwise).
- `.print` variables: `save` entries (`out` becomes `v(out)`); without `save`, `v(*)` plus the
  current of every request source. AC `vdb/vm/vp/vr/vi(x)` requests are turned into `v(x)`.

## Results

- CSV (`TIME,V(IN),V(OUT)` / AC `FREQ,Re(V(OUT)),Im(V(OUT))`) is parsed into a `Dataset`.
  Names are lower-cased (`v(out)`), x labels are `time`, `frequency`, the lower-cased sweep
  source for dc, and `op`. AC Re/Im pairs form a complex vector, so previews and CSV artifacts
  carry `vdb(out)` and `vp(out)` exactly as with ngspice. `I(Vd)` is the current into the `+`
  terminal. Nodes inside subcircuits (`V(XDUT:N1)`) are treated as internal and left out of
  the preview.
- Measures: Xyce writes `<deck>.mt0` (tran), `.ma0` (ac), `.ms0` (dc) with `NAME = value`
  lines (`NAME = FAILED` for a failed measure). The matching file is parsed; the run log is the
  fallback. Measures of an analysis type run in that analysis' deck. `.measure` is not available
  for `op`.
- Errors: `Netlist error ...` blocks (including Xyce's wrapped `at or near line N` and the detail
  line) and fatal/timestep/singular-matrix lines become `messages`; the generic
  "Simulation aborted" banner is used only if nothing else was found.

## Tests

`tests/unit/test_xyce.py`: golden decks, CSV parsing (tran, AC, dc, op), measure file parsing,
error parsing, binary and plugin resolution. `tests/integration/test_xyce.py`
(`requires_xyce`, excluded by `make test`): RC low-pass -3 dB point (159.155 Hz), RC tran,
op + dc + ac in one request, error messages, and an IHP SG13G2 five-transistor OTA at the tt
corner (DC gain 25.07 dB, same as ngspice).

**sky130A.** Xyce 7.10 reads the PDK's ngspice library `sky130.lib.spice` unchanged (the BSIM4
`level = 54` models are accepted as level 14, no plugin needed): the sky130 5T OTA gives DC gain
35.85 dB and GBW 22.85 MHz, matching ngspice's 35.85 dB / 22.84 MHz
(`tests/integration/test_sky130.py::test_xyce_loads_the_sky130_models_and_agrees_with_ngspice`).
The descriptor's `xyce` setup therefore reuses the ngspice file; the PDK ships no Xyce-specific
models.
