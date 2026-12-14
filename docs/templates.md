# Netlist templates

A library of starting circuits that belongs to no backend. A design starts from one at the Netlist
stage (web: Edit tab, "Start from template"), from the CLI (`aicdo design new NAME --template ID`) or
over the API. Any backend can then place, route or simulate it.

Not to be confused with the generator templates of a backend (`GET /backends/{name}/templates`,
BAG specs): those run a generator through `netlist.from_template`. A netlist template is plain
SPICE in the PDK's device models.

## Catalogue

Code in `src/aicdo/templates/`, data in `src/aicdo/templates/netlists/`. Each template is a
neutral netlist `<id>.sp` and its metadata `<id>.yaml`: id, name, description, category, top cell, ports with
roles (supply, ground, input, output, bias, clock), supported PDKs, a suggested simulation testbench
(`testbench`: a kind id of `aicdo.sim.testbench`: `amp_open` or `amp_buffer` (open and closed loop amplifier), `inv_vtc`, `inv_tran`, `tran`, `mirror_iv`,
`comparator`, `osc_freq`, ...; `testbench_roles`: port to rail role such as `input+`, `output-`, `bias_i`;
`testbench_bias` and `testbench_params` where the kind needs a value) and `uses` (the
templates whose subcircuits a hierarchical template instances). `tests/unit/test_template_testbenches.py`
checks every template against the rail.

The neutral form writes a transistor as `XM1 d g s b nmos w=4 l=0.5 ng=2` (`w` the total width in
micrometres, `l=lmin` the minimum length) and a MIM capacitor as `XC1 a b mimcap w=15 l=15`.
`profiles.yaml` holds one profile per PDK (device models, card layout, minimum length, a width scale,
the supply). `render_template(id, pdk)` writes the PDK's cards, so a new PDK needs a profile and no code:

| PDK | NMOS card of the inverter |
| --- | --- |
| ihp-sg13g2 | `XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u ng=2 m=1` |
| sky130A | `XN out in VSS VSS sky130_fd_pr__nfet_01v8 w=0.5 l=0.15 nf=2 mult=1` |

The converter reads both forms (`sky130A` got a card for the MIM capacitor in its descriptor for this).
Asking for a template on a PDK without a profile fails with a message that lists the supported PDKs, nothing is guessed.

| id | category | circuit |
| --- | --- | --- |
| `inverter` | logic | CMOS inverter, `.subckt inv in out VDD VSS` |
| `nand2` | logic | two-input NAND |
| `ota_5t` | amplifier | five-transistor OTA, bias `vb` from outside |
| `diff_pair` | amplifier | NMOS pair, diode-connected PMOS loads, tail source |
| `ota_two_stage` | amplifier | Miller OTA, compensation capacitor as a MIM device (no nulling resistor) |
| `current_mirror_nmos` | bias | 1:1 NMOS mirror |
| `comparator_strongarm` | comparator | StrongARM latch, clocked |
| `inv_chain` | hierarchical | buffer of four `inv` instances |
| `ring_oscillator` | hierarchical | NAND2 enable plus four `inv`, five inversions |

## API and CLI

- `GET /api/v1/netlist-templates?pdk=` lists the templates (with `pdk`, each says `supported`).
- `GET /api/v1/netlist-templates/{id}?pdk=` returns the metadata and the netlist text for the PDK (no text and a
  `message` when the PDK is not supported).
- `POST /api/v1/designs` takes `template` instead of `netlist` and renders it for the design's PDK.
- `POST /api/v1/designs/{name}/netlist/from-template` (`{template, pdk?}`) replaces the netlist of an
  existing design. The top cell is set and the stages after the netlist go stale.
- `POST /api/v1/designs/{name}/subckts/split` (`{subckt, name?}`) makes a subcircuit a design of its own and an
  abstract block of this one (below).
- CLI: `aicdo templates list [--pdk P]`, `aicdo templates show ID [--pdk P]` (both read the shipped catalogue and need no
  server) and `aicdo design new NAME --template ID [--pdk P]`.

## Demo: BAG inverter as an abstract block of a top circuit

The inverter subcircuit of the hierarchical templates has the ports and device names of BAG's `inv_analog` cell
(`in out VDD VSS`, devices `XN` and `XP`, IHP sizes NMOS 0.8 um and PMOS 1.2 um, 2 fingers), so that cell can stand in for it.

1. Create the top: `aicdo design new buf --pdk ihp-sg13g2 --template inv_chain`. The netlist holds the subcircuits `inv` and
   `inv_chain`.
2. Split the inverter off. Web: Netlist stage, Edit tab, section Hierarchy, "Make the inv subcircuit a separate design".
   API: `POST /designs/buf/subckts/split {"subckt": "inv"}`. This creates the design `buf_inv` (same PDK, top `inv`, only the `inv`
   subcircuit) and adds `AbstractBlock(cell="inv", from_design="buf_inv")` to `buf`. The top keeps its own copy of `inv`, which a
   backend binds to the abstract.
3. Build the inverter layout with BAG. Run `buf_inv` through Netlist, From template with backend `bag`
   and template `inv_analog`, then Cell creation with BAG, and export a GDS (`aicdo stage run buf_inv netlist -a from_template -b bag -p template=inv_analog`, see [backends/bag.md](backends/bag.md)).
   Any other backend works as well, for example native or ALIGN on the template's own netlist.
4. Lay out the top with a backend that takes abstract blocks: Cell creation on `buf`. The block `inv` is resolved from `buf_inv`'s GDS
   layout and netlist (`stages.resolve_abstracts`, the design needs a `gds` layout so give the cell run a GDS export) and is placed
   and routed as one fixed cell.

Names. A source design's GDS cell and top subcircuit usually carry its own name (a BAG cell takes the design name), which
need not be the subcircuit the top instances. `resolve_abstracts` keeps the three apart: the abstract's GDS cell is the
source layout's cell, the name it binds to is the subcircuit the top's netlist uses (the block's `cell`, else the source's
top), and when the source netlist defines its top under another name a renamed copy is written to
`<design>/abstracts/<cell>.sp`. A backend that finds no instance for an imported abstract says so with a `warning:`
(analace-kernel: "no instance bound to them"), since the worker would otherwise build the subcircuit from devices.

Which backends consume abstract blocks today: those that declare the session feature `abstracts`, which are `aicl` and `analace-kernel`
(see [backends/aicl-copilot-studio.md](backends/aicl-copilot-studio.md) and [backends/analace-kernel.md](backends/analace-kernel.md)). A backend without it ignores the
blocks and its result carries a warning. Native support is being added separately, see [backends/native.md](backends/native.md).

## Simulation sanity

`tests/integration/test_netlist_templates.py` simulates every template with ngspice and the real PDK models (IHP SG13G2 with
the PSP103 OSDI models, SKY130A with BSIM4) and prints the numbers (`pytest -s`). The simulation rail is being reworked: the
`testbench` field only records which bench fits, the test builds its own.
