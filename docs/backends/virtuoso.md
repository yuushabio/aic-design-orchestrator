# Virtuoso backend

Backend `virtuoso`: domains `layout`, `schematic`, `netlist`, `verify`, `sim`. Layout and schematic
editing go through [skillbridge](https://github.com/unihd-cag/skillbridge) (SKILL over a
socket); GDS and netlist export run Cadence CLI tools as subprocesses.

## Setup

Overview: [../install.md](../install.md#virtuoso).

1. `pip install 'aicdo[virtuoso]'` (extra `virtuoso = ["skillbridge>=1.7"]`; skillbridge is imported lazily).
2. In the Virtuoso CIW, load skillbridge's SKILL server and start it:
   `skillbridge path` prints the file; then
   `load("<path>/python_server.il")` and `pyStartServer` (optionally `pyStartServer ?id "myws"`).
3. Make sure the library you write to exists in `cds.lib`, and run AICDO where `cds.lib`
   is reachable (setting `cds_lib_dir`).

## Settings

| key | meaning |
|---|---|
| `workspace_id` | skillbridge workspace id (default: the default server) |
| `default_lib` | library used when a request path has no library |
| `cds_lib_dir` | directory holding `cds.lib`; cwd of strmout/strmin/si (default: project root) |
| `strmout_binary`, `strmin_binary`, `si_binary` | tool paths (defaults `strmout`, `strmin`, `si`) |
| `layer_map` | `{"1/0": ["M1", "drawing"], "2": ["M2", "pin"]}`: IR (layer/datatype) to Virtuoso layer-purpose. Unmapped layers fail the op before anything is written |
| `stream_layer_map` | stream layer-map file for `-layerMap` (strmout/strmin) |
| `tech_lib` | `-attachTechFileOfLib` for `strmin` |
| `symbol_map` | schematic symbols, see below |
| `port_directions` | `{"in": "input", "out": "output"}`; default `inputOutput` |
| `grid_pitch`, `grid_columns`, `label_height` | schematic grid (default 5.0 x 4 columns), layout label height (0.1) |
| `spice_simulator` | netlister for format `spice` (default `spectre`) |
| `spectre_binary` | spectre path (else `$AICDO_SPECTRE_BIN`, else `spectre` on PATH) |
| `verify_engine` | `pvs` or `calibre` (default: whichever is found, PVS first) |
| `pvs_binary`, `calibre_binary` | tool paths (else `$AICDO_PVS_BIN` / `$AICDO_CALIBRE_BIN`, else PATH; Calibre also `$MGC_HOME/bin`) |
| `drc_deck`, `lvs_deck` | deck path overriding the PDK descriptor |
| `turbo` | Calibre `-turbo N` (PVS: `-dp N`); omitted when unset |
| `extra_args` | extra verification flags (list or shell string) inserted before the rules/deck |
| `probe_timeout`, `timeout` | seconds for `Workspace.open` in probe (10), subprocess timeout |

## Addressing

`layout_path` is a library name (`mylib`) or `lib/cell/view`; empty uses `default_lib`.
The request's `cell` always names the cell; the view comes from the path (default `layout`,
`schematic` for schematic/netlist ops). `schematic.create` uses `out_path` the same way with
`name` as the cell. `netlist.export` takes `source_path` as `lib/cell/view` (`top` overrides the cell).

## Ops and SKILL calls

- `layout.create_cell`: `ddGetObj` (existing cellviews are left unchanged), `dbOpenCellViewByType(... "maskLayout" "w")`, `techGetTechFile`/`techGetDBUPerUU`, `dbSave`, `dbClose`.
- `layout.add_shapes`: open `"a"`, then `dbCreateRect` / `dbCreatePolygon` / `dbCreatePath` / `dbCreateLabel`, `dbSave`, `dbClose`. Coordinates are dbu divided by the cellview's DBUPerUU.
- `layout.place_instance`: opens target `"a"` and master (same lib, same view) `"r"`, `dbCreateInst` with orientation from the transform (`R0..R270`, `MX`, `MXR90`, `MY`, `MYR90`).
- `schematic.create`: Netlist devices on a grid via `schCreateInst`, a labelled `schCreateWire` stub per terminal (`schCreateWireLabel`), `schCreatePin` per port (masters `basic/ipin|opin|iopin`), then `schCheck`, `dbSave`. Check errors make the result `ok=False` (the cellview is still saved). Symbols come from `symbol_map`: key is the device model (or device name, or `kind:R`), value `{"lib","cell","view":"symbol","pins":[...terminal order...],"pin_offsets":{"D":[x,y]}}`. `kind:R`/`kind:C` default to `analogLib` `res`/`cap`. Without `pin_offsets`, pin positions are read from the symbol via `evalstring`.
- `layout.export_gds`: `strmout -library L -topCell C -view V -strmFile out.gds [-layerMap f] -logFile ...` in `cds_lib_dir`.
- `layout.import_gds`: `strmin -library L -strmFile f.gds [-topCell C] [-attachTechFileOfLib T] [-layerMap f]`.
- `netlist.export`: writes `si.env` in `<run_dir>/si_<cell>/` and runs `si -batch -command nl -cdslib cds.lib -rundir <dir>`. `cdl` or `lvs_mode` use `auCdl`; `spice` uses `spice_simulator`.
- `sim.run`: Spectre through its CLI (not skillbridge), see below.
- `verify.drc`, `verify.lvs`: Calibre or PVS through their CLIs, see Verification below.

## Simulation (`sim.run`)

Code: `backends/virtuoso/spectre.py`. Runs `spectre +escchars -format psfascii -raw <out>/psf deck.scs`
in `<run_dir>/spectre/` (or `out_dir`) through `run_tool`; the log is `spectre.log`.

- **Deck**: native Spectre for analyses (`dc` for op and sweeps with `dev=V<src> param=dc`, `ac` with
  `dec=`/`lin=` (octave sweeps become `log=<points>`), `tran` (`uic` maps to `ic=node`)) and
  `options temp=`. The design netlist, SPICE model libraries and the voltage sources sit in
  `simulator lang=spice` sections, so the user's SPICE and waveform strings are not translated.
  The netlist is copied to `design.sp` without `.end` and `.include`d; if `top` names a subckt it
  is instantiated as `xdut` with nets named like its ports. SPICE suffixes (`1meg`, `100m`) are
  converted to floats because Spectre reads `M` as milli. `control` is appended verbatim
  (Spectre syntax). Request `variants` are not run; each is reported as a message. `save` becomes a `save` statement and selects the preview traces.
- **Models**: `options.model_files`, a JSON string (request options hold scalars only) of
  `[[path, section], ...]`; `.scs` files become `include "f" section=s`, other files
  `.lib "f" s` (or `.include` without a section). A missing section falls back to `corner`;
  `{corner}` in a section is substituted. If absent, the PDK descriptor field `sim.spectre`
  (`libs` or `model_files`, same shapes; read with `getattr`) is used, with relative paths
  resolved against `pdk_root`.
- **Measures**: not supported. Each is reported as a "not evaluated" message and `measures` stays empty.
- **Results**: every file in the raw directory that starts with `HEADER` is parsed as PSF ASCII.
  One CSV artifact (`kind=waveform`, metadata `analysis`/`type`/`x`) per analysis holds the full
  data; `vectors` holds up to 16 traces per analysis (the `save` names, else node voltages first),
  each decimated to at most 400 points. Complex AC data gives `<name>` (magnitude) and
  `<name>:phase` (degrees). The deck (`metadata.role=deck`) and log are returned as artifacts.
- **Probe**: the backend is available if skillbridge or spectre works. `details.skill` and
  `details.spectre` report each; an op whose side is missing fails with a clear message.

## Verification (`verify.drc`, `verify.lvs`)

Code: `backends/virtuoso/verify.py` (engine lookup, command lines, runsets, parsers) and the
`_drc`/`_lvs` methods in `backend.py`.

**Setup.** Install Calibre and/or PVS (Pegasus) and put the binary on PATH or set
`calibre_binary` / `pvs_binary`. `verify_engine` (or `options.engine` per request) picks one;
otherwise the first found wins, PVS before Calibre. The capabilities always list both ops (with a
note); a missing engine or deck fails the op with a clear message. The probe reports
`details.verify = {engines: {pvs, calibre}, selected}` and counts an installed engine as available.

**Decks.** Order: request `deck` / `options.deck`, then the `drc_deck` / `lvs_deck` setting, then the
PDK descriptor fields `drc_deck_calibre`, `lvs_deck_calibre`, `drc_deck_pvs`, `lvs_deck_pvs`
(relative to `pdk_root`). The open IHP PDK ships no Calibre/PVS decks, so its descriptor has none
and a deck must be given explicitly.

**Inputs.** `layout_path` is `lib` / `lib/cell/view` (streamed out with `strmout`, as in
`layout.export_gds`) or a `.gds` file (then `cell` is required). For LVS, `netlist_path` is used if
given; if it is empty, the `lib/cell/schematic` is exported as CDL via `netlist.export` (`si`, `auCdl`).
Output goes to `out_dir`, default `<run_dir>/<engine>_drc|lvs/`.

**Calibre.** A generated rules wrapper sets `LAYOUT PATH/PRIMARY/SYSTEM`, `DRC RESULTS DATABASE ... ASCII`,
`DRC SUMMARY REPORT` (LVS: `LVS SOURCE PATH/PRIMARY/SYSTEM`, `LVS REPORT`) and then `INCLUDE`s the deck.
Runs `calibre -drc|-lvs -hier [-turbo N] [extra_args] <rules>`.

**PVS.** `pvs -drc -top_cell C -gds X -run_dir D [-dp N] [extra_args] <deck>`; LVS adds
`-source_cdl N -source_top_cell C`. Results are looked up in the run dir: `*.sum`, `*drc_errors.ascii`
(or `*.ascii`), `*.rep`.

**Results.** `DrcResult`: `violations`, `categories` (rule -> count), `engine`, `runtime_s`; ok when
there are no violations. `LvsResult`: `match`, `mismatches` (object-count differences and lines
mentioning mismatches/discrepancies), `engine`, `runtime_s`. Artifacts: summary/report
(`drc_report` / `lvs_report`), ASCII results, runset, log. DRC markers are parsed from the ASCII
database into `virtuoso_drc_markers.json` (same shape as `aicl_drc_markers.json`, um), which
`core.layoutview.load_markers` reads, so the viewer shows them.

**Tested with fakes only.** `tests/unit/test_virtuoso_verify.py` uses fake `calibre`, `pvs`, `strmout`
and `si` scripts that copy the hand-written outputs in `tests/fixtures/virtuoso/verify/`. Covered:
clean and violating DRC, LVS correct and incorrect, both engines, deck precedence and missing decks,
missing binary, engine selection, marker parsing. The fixtures are written from memory of the
documented layouts and are not captured tool output.

**Needs a real Cadence/Siemens install to validate:**
- Calibre: the exact ASCII RDB layout (`CN` check headers, `p`/`e` shapes, precision header line), the
  summary lines (`RULECHECK ... TOTAL Result Count`, `TOTAL DRC Results Generated`), the LVS report
  verdict/table wording, `INCLUDE` of PDK decks that set their own `LAYOUT`/`DRC RESULTS` statements
  (these can conflict with the wrapper), and exit codes.
- PVS: the flags (`-run_dir`, `-source_cdl`, `-source_top_cell`, `-dp`), output file names in the run
  dir, and the ASCII/summary/report formats (the parsers reuse the Calibre-style ones).
- Marker coordinates (database units divided by the header precision) against a real layout.

## Status

Developed against a mocked skillbridge only; nothing here has run against a real Virtuoso.
Check on first use: the exact `si` flags/`si.env` keys for your IC version, `techGetDBUPerUU`
availability, and the symbol pin lookup expression.

Spectre assumptions to validate on a real install: output file names/extensions in the raw
directory (detected by `HEADER`, not by name), PSF ASCII layout of complex and single-point
results, `.lib` sections in `lang=spice` mode, `dc dev=... param=dc` sweeps, `ic=node` for `uic`,
and that SPICE-language `.include` of a netlist with `.subckt` works with `+escchars`. The integration marker is `requires_virtuoso`.
