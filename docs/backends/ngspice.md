# ngspice backend

Backend `ngspice` (domain `sim`) implements `sim.run` by writing a deck into the run
directory and running `ngspice -b deck.cir` there. Data comes back through ASCII raw files.

## Setup

Installing the tool: [../install.md](../install.md#ngspice).

Binary resolution (same as the other backends): setting `binary`, then `PATH`, then
`~/Workspace/tools/ngspice/bin/ngspice`. Settings: `binary`, `timeout` (seconds).
Tested with ngspice 45.2 (OSDI support is required for the IHP PDK).

## Simulation rail

1. Use the design's netlist or browse for a separate extracted SPICE file. Set the top
   subcircuit if the extracted file uses a different name.
2. Load a testbench for the circuit's single-ended or differential inputs and outputs. The
   template fills editable voltage sources, analyses and signals to record. Check the proposed
   pin names and enter the supply and DC bias voltages. Add other sources the circuit needs.
   **Extra ports** (under the port role table) add a V or I source, a resistor, a capacitor or an
   inductor on any port or, for a netlist source, any internal net, to a reference node (ground by
   default): a bias on a node that is no role, a second stimulus, an extra load. They are saved
   with the testbench and recorded in the run (`testbench.extra`). An internal net is made a port of
   the top subcircuit in a copy of the netlist (`exposed_<name>`) in the run directory. The CLI:
   `aicdo sim ... --extra "vb:i:dc=10u" --extra "out:c:1p"`.
3. Run the stage and open **Waveform**. Pick AC response, transient, DC sweep, or custom signals.
   The plot selection and the overlaid run are remembered per design in this browser (they survive
   a stage switch; a new run with other signals keeps the selected signals it still has, or selects
   its own). A layout simulation shows its running child job's progress right away. The CSV
   artifacts hold the recorded waveform data.

## The deck (`deck.cir`)

In order:

1. title comment;
2. `.lib <file> <section>` for each PDK library, with the section chosen by `request.corner`
   (default: the PDK's `default_corner`), plus any plain `.include` lines of the PDK;
3. `.include <netlist>`;
4. if `top` is a subcircuit of the netlist: `Xdut <ports...> <top>`, nets named after the ports;
5. sources `V<name> node ref [dc X] [ac Y] [wave]`;
6. `.options` (from `request.options`), `.temp`, `.save` (from `save`);
7. `.meas <analysis> <name> <expr>` (analysis defaults to the first non-op analysis);
8. a `.control` block: `set filetype=ascii`, then per analysis the command followed by
   `write <i>_<type>.raw`, then each request variant (`alter v<src> ac|dc = <v>` for the changed
   sources, the variant's analyses with `write <variant>_<k>_<type>.raw`, and `meas <analysis>
   <name> <expr>` for the measures that read the variant), then the sources restored and the base
   analysis run again (the `.meas` cards fire after every run of their type and the last value
   counts, so the base run must be last), then the raw `control` text (verbatim; if the text
   itself contains `.control`, it is appended after `.endc` instead). PARAM measures that combine
   several runs have no card: AICDO computes them from the printed values (`variants` and
   `measure_engine` in `docs/architecture.md`);
9. `.end`.

The deck is returned as a `spice` artifact, the log as `log`.

OSDI models are preloaded through a `.spiceinit` written next to the deck (ngspice must know
the OSDI models before it parses the netlist; this is also what the IHP PDK's own `.spiceinit`
does). The PDK's `sim.ngspice.osdi` and `init` lines go there.

## Results

- `measures`: `name = value` lines of the log, under the requested names. A failed measure
  yields the string ngspice printed and a message.
- `vectors`: preview of at most 8 traces with at most 400 points each. Requested `save`
  vectors come first, otherwise top-level voltages (subcircuit-internal and device-internal
  nodes are skipped). AC vectors become magnitude `vdb(x)` (dB) and phase `vp(x)` (degrees);
  dB traces take the trace budget before phases. Operating-point results are one-point traces
  with `x_label = "op"` and are listed last.
- `artifacts`: one `waveform` CSV per analysis (`waveform_<i>_<type>.csv`; all vectors, first
  column the sweep variable, complex vectors as `vdb(x)` and `vp(x)` columns).
- Failures: `Error...` lines and known fatal conditions (singular matrix, timestep too small,
  unknown subckt, ...) from the log become `messages`; `ok` is false when a requested
  analysis produced no data.

## PDK simulation section

`PdkDescriptor.sim` maps a simulator (`ngspice`, `xyce`, `spectre`) to a `SimSetup`:

```yaml
sim:
  ngspice:
    default_corner: tt
    osdi: [libs.tech/ngspice/osdi/psp103.osdi, ...]
    init: []                      # extra .spiceinit lines
    includes: []                  # plain .include files
    libs:
      - file: libs.tech/ngspice/models/cornerMOSlv.lib
        sections: {tt: mos_tt, ss: mos_ss, ff: mos_ff, sf: mos_sf, fs: mos_fs}
      - file: libs.tech/ngspice/models/cornerRES.lib
        sections: {tt: res_typ, ss: res_wcs, ff: res_bcs, sf: res_typ, fs: res_typ}
```

Paths are relative to `pdk_root` (a setup with `overlay: true`, as `vacask` has, hangs off a
converted-model root from the backend's config instead; see [vacask.md](vacask.md)). `desc.sim_libs("ngspice", corner)` returns the resolved
`(file, section)` pairs; libraries without a section for the corner are skipped, an unknown
corner raises `ValueError`. `ihp-sg13g2` has `ngspice` and `xyce` setups (tt/ss/ff/sf/fs);
`sky130A` has `ngspice` and `xyce` setups pointing at `libs.tech/ngspice/sky130.lib.spice`
(sections tt/ss/ff/sf/fs; verified: the 5T OTA of `tests/fixtures/sky130/ota5t.spice` gives
35.85 dB and 22.84 MHz gain-bandwidth at tt). sky130 netlists write `w` / `l` as plain
micrometres; see [../pdks.md](../pdks.md) for the model-bin pitfalls.

## Reuse for other simulators

`aicdo.sim` is simulator-neutral: `source_card`, `measure_card`, `dut_card`, `subckt_ports`,
`fmt_num`, `quote_path` (deck pieces), `Dataset` + `preview_traces` + `write_csv` +
`downsample` (data), `parse_ascii_raw` (SPICE3 raw), `parse_meas_log`, and
`aicdo.sim.result.build_result` which turns datasets into a `SimResult` with preview, CSVs,
deck and log artifacts. A Xyce or Spectre backend only builds its own deck/argv and fills
`Dataset`s.

## Tests

`tests/unit/test_sim.py` (golden deck, raw parser, measures, downsampling);
`tests/integration/test_ngspice.py` (`requires_ngspice`): RC low-pass -3 dB frequency and an
IHP five-transistor OTA op + AC.
